"""kk-Ai ExamBoost 模型接入层：零配置优先，逐级回落，限流自动重试。

通道优先级（先能用的先用，用户什么都不用填）：
  1. 用户自定义配置（设置页手动填写）
  2. 本机 dsh-our-free-model「本地转发」(127.0.0.1:18899 + 落盘 forwardKey)
  3. 本机 dsh-our-free-model 独立服务 (127.0.0.1:18900)
  4. Kilo 匿名网关 —— 无需 Key、无需登录，29 个免费模型，响应快（主力通道）
  5. Pollinations 匿名池 —— 无需 Key，但每 IP 约 45 秒 1 次（备用）

限流处理：429/402 会读取 Retry-After 或退避等待，然后换下一个通道重试，
所以用户看到的效果是"多等几秒但一定能出结果"，而不是报错。
"""
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# 超时可由环境变量覆盖；默认探测 6s，对话 120s。
# 说明：旧版对话超时固定 180s（部分链路 240s），偏长易造成长时间等待；
# 这里给一个可配置上限，EB_TIMEOUT_CHAT 可在 10–180s 之间调整，超出会被钳制。
def _env_float(name, default, lo, hi):
    try:
        v = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


TIMEOUT_PROBE = _env_float("EB_TIMEOUT_PROBE", 6, 2, 30)
TIMEOUT_CHAT = _env_float("EB_TIMEOUT_CHAT", 120, 10, 180)
MAX_RETRY_WAIT = 50

# 健康状态枚举：
#   True      探测成功，通道可用
#   False     探测完成但不可用（见 error / error_kind）
#   "unknown" 尚未完成探测，不能视为可用
STATUS_UNKNOWN = "unknown"

KILO_BASE = "https://ai-gateway.kilo.ai/api/v1"
KILO_HEADERS = {
    "http-referer": "https://kilo.ai/",
    "x-title": "kk-Ai ExamBoost",
    "user-agent": "kk-Ai-ExamBoost/4.5",
}
KILO_MODELS = ["kilo-auto/free", "openrouter/free", "nvidia/nemotron-3.5-lightning:free"]

ANON_BASE = "https://text.pollinations.ai/v1"

# 小K 中转站（账号额度通道）：主站登录后由父页 postMessage 传入 Key，
# 每次 AI 请求带 X-Relay-Key 头，这里按请求注入到候选链最前面。
import os as _os
RELAY_BASE = _os.environ.get("EB_RELAY_BASE", "https://kcbnsjcrhnekkltdxuhi.supabase.co/functions/v1/ai-auth/v1")
RELAY_MODEL = _os.environ.get("EB_RELAY_MODEL", "DeepSeek-V4-Flash")


def relay_provider(key):
    """中转站通道（走用户站内余额）。不预探测，状态为 unknown，调用失败由 chat_chain 降级。"""
    return {
        "id": "relay", "label": "小K 中转站（账号额度）",
        "desc": "登录主站后自动启用，走站内余额",
        "base_url": RELAY_BASE.rstrip("/"), "key": key, "model": RELAY_MODEL,
        "available": STATUS_UNKNOWN, "models": [], "error": "尚未探测",
        "error_kind": "unknown", "last_checked": 0, "anon": False,
        "headers": {}, "weight": -1,
    }
ANON_MODELS = ["openai", "searchgpt"]

# 全局节流：记录每个通道的下次可用时间，避免连续撞限流
_throttle = {"lock": threading.Lock(), "until": {}}


def _wait_ok(pid):
    with _throttle["lock"]:
        return _throttle["until"].get(pid, 0) <= time.time()


def _set_wait(pid, seconds):
    with _throttle["lock"]:
        _throttle["until"][pid] = time.time() + max(0, min(seconds, MAX_RETRY_WAIT))


def _retry_after(headers, default):
    try:
        v = headers.get("Retry-After") if headers else None
        if v:
            return max(1, min(MAX_RETRY_WAIT, int(float(v))))
    except (ValueError, TypeError, AttributeError):
        pass
    return default


def _dsh_home() -> Path:
    return Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh")


def read_ofm_settings():
    """读取 dsh-our-free-model 落盘配置。"""
    p = _dsh_home() / "our-free-model" / "settings.json"
    if not p.exists():
        return None
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None
    fwd = cfg.get("forward") or {}
    host = fwd.get("host") or "127.0.0.1"
    if not (host.startswith("127.") or host == "localhost"):
        host = "127.0.0.1"
    port = fwd.get("port") or 18899
    return {
        "base_url": f"http://{host}:{port}/v1",
        "key": cfg.get("forwardKey") or "",
        "port": port,
        "enabled": fwd.get("enabled") is True,
    }


def classify_error(status, data):
    """把探测/调用结果归类到稳定的错误类别，供前端与测试判断。

    返回 one of: ok / dns / tls / timeout / auth / rate_limit / http /
    model_missing / unknown。
    """
    if status == 200:
        return "ok"
    if status == 0:
        text = str(data or "").lower()
        if "timeout" in text or "timed out" in text:
            return "timeout"
        if "name or service not known" in text or "nodename nor servname" in text or "gaierror" in text:
            return "dns"
        if "ssl" in text or "certificate" in text or "tls" in text:
            return "tls"
        return "http"
    if status in (401, 403):
        return "auth"
    if status in (402, 429):
        return "rate_limit"
    if status == 404:
        return "model_missing"
    if status in (400, 404) and isinstance(data, dict):
        msg = str(data.get("error") or "").lower()
        if "model" in msg and ("not" in msg or "missing" in msg or "exist" in msg):
            return "model_missing"
    if status >= 500:
        return "http"
    return "unknown"


def http_json(url, payload=None, headers=None, timeout=TIMEOUT_CHAT):
    """返回 (status, data_or_text, retry_after_seconds, error_kind)。异常不抛，交调用方回落。"""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    for k, v in (headers or {}).items():
        if v:
            req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(body), 0, "ok"
            except json.JSONDecodeError:
                return resp.status, body, 0, "ok"
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:600]
        except OSError:
            pass
        ra = _retry_after(e.headers, 0)
        if not ra:
            m = re.search(r"Retry after (\d+)s", detail)
            if m:
                ra = max(1, min(MAX_RETRY_WAIT, int(m.group(1))))
        try:
            parsed = json.loads(detail)
        except json.JSONDecodeError:
            parsed = detail
        return e.code, parsed, ra, classify_error(e.code, parsed)
    except socket.timeout:
        return 0, "timeout", 0, "timeout"
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        text = f"{type(reason).__name__}: {reason}"
        if isinstance(reason, socket.timeout):
            return 0, text, 0, "timeout"
        if isinstance(reason, socket.gaierror):
            return 0, text, 0, "dns"
        if "ssl" in text.lower() or "certificate" in text.lower():
            return 0, text, 0, "tls"
        return 0, text, 0, "http"
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}", 0, classify_error(0, f"{type(e).__name__}: {e}")


def _friendly(status, msg):
    if status == 0:
        return "连不上（服务未启动或网络不可达）"
    if status in (401, 403):
        return "需要密钥或被拒绝（401/403）"
    if status == 404:
        return "该地址没有对应接口（404）"
    if status in (402, 429):
        return "触发免费额度限流，稍等会自动换通道重试"
    if status >= 500:
        return f"上游服务异常（HTTP {status}）"
    return f"HTTP {status}: {str(msg)[:140]}"


def probe_models(base_url, key="", extra_headers=None):
    """探测 /models 清单。

    返回 (ok, models, err, error_kind, last_checked)。探测失败时 ok=False，
    绝不乐观标记可用；error_kind 取值见 classify_error。
    """
    url = base_url.rstrip("/") + "/models"
    headers = dict(extra_headers or {})
    if key:
        headers["Authorization"] = f"Bearer {key}"
    status, data, _, kind = http_json(url, headers=headers, timeout=TIMEOUT_PROBE)
    last_checked = int(time.time())
    if status == 200 and isinstance(data, dict):
        ids = [m.get("id") for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")]
        if not ids:
            ids = [m.get("id") for m in (data.get("models") or []) if isinstance(m, dict) and m.get("id")]
        return True, ids[:80], "", "ok", last_checked
    if status == 200 and isinstance(data, list):
        return True, [str(x.get("id") if isinstance(x, dict) else x) for x in data][:80], "", "ok", last_checked
    msg = data.get("error") if isinstance(data, dict) else data
    return False, [], _friendly(status, msg), kind, last_checked


def discover(custom=None):
    """返回候选通道列表（按优先级），并发探测各通道，避免离线/慢网串行等待。"""
    ofm = read_ofm_settings()
    standalone_key = (custom or {}).get("ofm_standalone_key", "")

    def probe_custom():
        return probe_models(custom["base_url"], custom.get("api_key", ""))

    def probe_ofm():
        return probe_models(ofm["base_url"], ofm["key"])

    def probe_standalone():
        return probe_models("http://127.0.0.1:18900/v1", standalone_key)

    def probe_kilo():
        return probe_models(KILO_BASE, "", KILO_HEADERS)

    def probe_anon():
        return probe_models(ANON_BASE, "")

    jobs = {
        "custom": probe_custom if (custom and custom.get("base_url")) else None,
        "ofm-forward": probe_ofm if ofm else None,
        "ofm-standalone": probe_standalone,
        "kilo": probe_kilo,
        "anon": probe_anon,
    }
    results = {}
    with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
        futures = {k: pool.submit(fn) for k, fn in jobs.items() if fn}
        for k, fut in futures.items():
            try:
                results[k] = fut.result()
            except Exception as e:  # 单个通道探测异常不影响其他通道
                results[k] = (False, [], _friendly(0, str(e)), "unknown", int(time.time()))

    out = []
    if "custom" in results:
        ok, models, err, kind, checked = results["custom"]
        out.append({
            "id": "custom", "label": "自定义服务", "desc": custom["base_url"],
            "base_url": custom["base_url"].rstrip("/"), "key": custom.get("api_key", ""),
            "model": custom.get("model", ""), "available": ok, "models": models,
            "error": err, "error_kind": kind, "last_checked": checked,
            "anon": False, "headers": {}, "weight": 0,
        })

    if ofm:
        ok, models, err, kind, checked = results["ofm-forward"]
        out.append({
            "id": "ofm-forward", "label": "本机免费模型（本地转发）",
            "desc": f"dsh-our-free-model 端口 {ofm['port']}" + ("" if ofm["enabled"] else "（转发开关未开）"),
            "base_url": ofm["base_url"], "key": ofm["key"], "model": "",
            "available": ok, "models": models,
            "error": "" if ok else ("请在本地转发客户端（如 dsh-our-free-model）设置里打开「本地转发」开关"
                                    if not ofm["enabled"] else err),
            "error_kind": kind if ok else ("switch_off" if not ofm["enabled"] else kind),
            "last_checked": checked,
            "anon": False, "headers": {}, "weight": 1,
            "switch_hint": not ofm["enabled"],
        })

    ok, models, err, kind, checked = results["ofm-standalone"]
    out.append({
        "id": "ofm-standalone", "label": "本机免费模型（独立服务）", "desc": "端口 18900",
        "base_url": "http://127.0.0.1:18900/v1", "key": standalone_key, "model": "",
        "available": ok, "models": models, "error": err, "error_kind": kind,
        "last_checked": checked,
        "anon": False, "headers": {}, "weight": 2,
    })

    # Kilo 匿名网关：探测结果如实反映，失败不再乐观标记 available=True
    ok, all_models, err, kind, checked = results["kilo"]
    kilo_models = [m for m in all_models if ":free" in m or m.endswith("/free") or "auto" in m][:40] \
        if ok else list(KILO_MODELS)
    out.append({
        "id": "kilo", "label": "Kilo 免费网关（推荐）",
        "desc": "无需登录、无需 Key，免费模型清单以实际探测为准",
        "base_url": KILO_BASE, "key": "", "model": KILO_MODELS[0],
        "available": ok, "models": kilo_models or list(KILO_MODELS),
        "error": "" if ok else f"清单探测失败：{err}",
        "error_kind": kind, "last_checked": checked,
        "anon": True, "headers": dict(KILO_HEADERS), "weight": 3,
    })

    # Pollinations 备用：探测失败如实标记不可用
    ok2, m2, err2, kind2, checked2 = results["anon"]
    out.append({
        "id": "anon", "label": "Pollinations 匿名池（备用）",
        "desc": "无需登录；同一网络约 45 秒 1 次，限流时会自动改用 Kilo",
        "base_url": ANON_BASE, "key": "", "model": "openai",
        "available": ok2, "models": m2 or list(ANON_MODELS),
        "error": "" if ok2 else f"清单探测失败：{err2}",
        "error_kind": kind2, "last_checked": checked2,
        "anon": True, "headers": {}, "weight": 4,
    })
    return out

def quick_providers(custom=None):
    """未探测的乐观候选链：界面与首次对话零等待，后台探测完成后替换。

    注意：尚未探测的通道 available 一律为 "unknown"，不得预先标记 True；
    前端据此显示"检测中"，不能把未知状态当成可用。
    """
    ofm = read_ofm_settings()
    standalone_key = (custom or {}).get("ofm_standalone_key", "")
    out = []
    if custom and custom.get("base_url"):
        out.append({
            "id": "custom", "label": "自定义服务", "desc": custom["base_url"],
            "base_url": custom["base_url"].rstrip("/"), "key": custom.get("api_key", ""),
            "model": custom.get("model", ""), "available": STATUS_UNKNOWN, "models": [],
            "error": "正在后台检测…", "error_kind": "unknown", "last_checked": 0,
            "anon": False, "headers": {}, "weight": 0,
        })
    if ofm:
        out.append({
            "id": "ofm-forward", "label": "本机免费模型（本地转发）",
            "desc": f"dsh-our-free-model 端口 {ofm['port']}" + ("" if ofm["enabled"] else "（转发开关未开）"),
            "base_url": ofm["base_url"], "key": ofm["key"], "model": "",
            "available": STATUS_UNKNOWN, "models": [], "error": "正在后台检测…",
            "error_kind": "unknown", "last_checked": 0,
            "anon": False, "headers": {}, "weight": 1, "switch_hint": not ofm["enabled"],
        })
    out.append({
        "id": "ofm-standalone", "label": "本机免费模型（独立服务）", "desc": "端口 18900",
        "base_url": "http://127.0.0.1:18900/v1", "key": standalone_key, "model": "",
        "available": STATUS_UNKNOWN, "models": [], "error": "正在后台检测…",
        "error_kind": "unknown", "last_checked": 0,
        "anon": False, "headers": {}, "weight": 2,
    })
    out.append({
        "id": "kilo", "label": "Kilo 免费网关（推荐）",
        "desc": "无需登录、无需 Key，免费模型清单以实际探测为准",
        "base_url": KILO_BASE, "key": "", "model": KILO_MODELS[0],
        "available": STATUS_UNKNOWN, "models": list(KILO_MODELS), "error": "正在后台检测…",
        "error_kind": "unknown", "last_checked": 0,
        "anon": True, "headers": dict(KILO_HEADERS), "weight": 3,
    })
    out.append({
        "id": "anon", "label": "Pollinations 匿名池（备用）",
        "desc": "无需登录；同一网络约 45 秒 1 次，限流时会自动改用 Kilo",
        "base_url": ANON_BASE, "key": "", "model": "openai",
        "available": STATUS_UNKNOWN, "models": list(ANON_MODELS), "error": "正在后台检测…",
        "error_kind": "unknown", "last_checked": 0,
        "anon": True, "headers": {}, "weight": 4,
    })
    return out


def _is_available(p):
    """available 为 True 才算可用；False / "unknown" 都不可作为默认通道。"""
    return p.get("available") is True


def pick_default(providers):
    # 与 discover()/chat_chain() 的优先级保持一致：用户自定义配置优先。
    for pid in ("relay", "custom", "ofm-forward", "ofm-standalone"):
        for p in providers:
            if p["id"] == pid and _is_available(p):
                return p
    for p in sorted(providers, key=lambda x: x.get("weight", 9)):
        if _is_available(p):
            return p
    return None


def _extract_content(data):
    try:
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        content = (msg.get("content") or "").strip()
        if not content:
            content = (choice.get("text") or "").strip()
        return content
    except (IndexError, AttributeError, TypeError):
        return ""


# 各通道的备用模型：主模型被上游拒绝/下线时自动换下一个
FALLBACK_MODELS = {
    "anon": ["openai", "searchgpt", "openai-fast"],
    "kilo": ["kilo-auto/free", "openrouter/free"],
}


def chat(base_url, key, model, messages, temperature=0.7, timeout=TIMEOUT_CHAT,
         max_tokens=None, headers=None, fallback_models=None):
    hdr = dict(headers or {})
    if key:
        hdr["Authorization"] = f"Bearer {key}"
    candidates = [model or "openai"]
    for fm in (fallback_models or []):
        if fm and fm not in candidates:
            candidates.append(fm)
    last_err = ""
    for i, m in enumerate(candidates):
        body = {"model": m, "messages": messages, "temperature": temperature}
        if max_tokens:
            body["max_tokens"] = int(max_tokens)
        status, data, retry_after, _kind = http_json(base_url.rstrip("/") + "/chat/completions",
                                              body, hdr, timeout)
        if status == 200 and isinstance(data, dict):
            content = _extract_content(data)
            if content:
                return True, content, "", 0
            last_err = "模型返回空内容，可重试或换模型"
            continue
        msg = data.get("error") if isinstance(data, dict) else data
        if isinstance(msg, dict):
            msg = msg.get("message") or json.dumps(msg, ensure_ascii=False)
        last_err = _friendly(status, msg)
        # 限流/额度问题：换模型也没用，直接返回让上层换通道
        if retry_after or status in (402, 429):
            return False, "", last_err, retry_after
        # 模型名无效/不存在/上游不可用：试下一个备用模型
        low = str(msg).lower()
        if i + 1 < len(candidates) and (status in (400, 404, 503) or
                "invalid model" in low or "not found" in low or "unknown model" in low or
                "does not exist" in low or "unavailable" in low):
            continue
        return False, "", last_err, retry_after
    return False, "", last_err, 0


def chat_chain(providers, messages, temperature=0.7, timeout=TIMEOUT_CHAT,
               max_tokens=None, retries=1):
    """按优先级尝试；限流则退避后重试同一通道，仍失败就换下一个。

    返回 (ok, 文本, 使用的 provider_id, 错误列表)。
    """
    errors = []
    for p in providers:
        if not p.get("base_url"):
            continue
        pid = p["id"]
        for attempt in range(max(1, retries + 1)):
            if not _wait_ok(pid):
                errors.append(f"{p['label']}：限流冷却中，跳过")
                break
            ok, text, err, retry_after = chat(
                p["base_url"], p.get("key", ""), p.get("model", ""), messages,
                temperature, timeout, max_tokens, p.get("headers"),
                fallback_models=FALLBACK_MODELS.get(pid, []))
            if ok:
                return True, text, pid, errors
            errors.append(f"{p['label']}：{err}")
            # 限流：登记冷却时间，换下一通道（不原地死等，避免用户干等）
            if retry_after:
                _set_wait(pid, retry_after)
                break
            if "空内容" in err and attempt < retries:
                time.sleep(1.2)
                continue
            break
    return False, "", None, errors


def chain_summary(providers):
    """给前端/日志用的一句话说明。只统计探测后确认为可用的通道。"""
    ready = [p["label"] for p in providers if _is_available(p)]
    return "、".join(ready[:3]) if ready else "无可用通道"
