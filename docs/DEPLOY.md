# 公网部署指南

> 本文已与当前 Supabase 持久化方向对齐。旧版 Render 免费层、`eb_device_data`
> 表与面向 anon 的宽松读写策略均已不再使用；历史背景见
> [`PLATFORM-MIGRATION.md`](./PLATFORM-MIGRATION.md)。

## 目标拓扑（现行方向）

- **GitHub**：源码、题库快照、Pull Request、自动化测试（`.github/workflows/tests.yml`）。
- **Cloudflare**：主站外壳与 ExamBoost 前端静态资源（Assets）；同源 API 网关，负责把账号密钥转发给 Supabase Edge Function，不向前端泄露服务端密钥。
- **Supabase Postgres**：持久化的唯一事实来源。用户学习数据按主站账号隔离存储。
- **Supabase Edge Function**：`examboost-data`，承载题库读取、答题、错题、FSRS、试卷、资料、AI 等路由；服务端使用 `service_role` 访问数据库。

> 说明：本地 Python 版（`app/server.py`）在未配置云端时仍使用本地 JSON 文件存储，便于离线开发与单机使用；二者数据互不自动同步。

## 数据表与访问边界（现行）

- 有效数据表：`public.eb_account_data`，复合主键 `(account_id, dataset)`；另有 `public.eb_account_settings`。
- 两张表均已开启 RLS；**`anon` / `authenticated` 角色没有表授权与策略**。
- 只有受信的服务端角色（`service_role` 及 `llm_proxy_app`）拥有表授权并绕过 RLS；这些凭证只存在于 Edge Function 服务端，不下发到浏览器。
- Edge Function 通过主站既有 `ai-auth /auth/me` 校验账号密钥，由可信响应推导 `account_id`；**不相信前端传入的账号 ID**，也不向前端回传服务端密钥。

迁移历史：早期基于浏览器随机设备标识的 `eb_device_data` 方案不作为用户身份；曾尝试的 `auth.users` 版本 `eb_user_data` 已无数据并随迁移 `202612260006` 下线。

## 本地开发 / 单机运行

```bash
cd app
python3 server.py --port 3000 --data-dir ~/examboost-data
```

- 纯 Python 标准库，无第三方付费依赖。
- 学习数据写在 `data/` 目录，默认不上传；AI 请求只在调用模型通道时发生。
- 前端为单页 hash 路由，可在 iframe 内运行；资源与 API 均走相对路径，不写死 localhost。

## 版本与快照一致性

- 机器可读版本清单：`app/version_manifest.json`（源码版本、题库提交、题库快照 SHA-256、分类版本、API 契约版本）。
- 校验脚本：`python3 scripts/check_versions.py`，会比对清单与 `server.py` 的 `VERSION`、Edge Function 的 `BANK_COMMIT`、关键文件存在性以及题库快照哈希与题量；CI（`tests.yml`）在单元测试前运行。
- Edge Function 里的 `BANK_COMMIT` 必须与清单 `bank_commit` 一致；发布新题库快照前需同步更新两者。

## 尚未在本环境验证的事项（待实测）

以下不能仅凭源码确认，需要在真实 Supabase / Cloudflare 环境验证：

- 生产域名上各 API 路由是否全部可用；
- 双账号越权访问隔离（读取 / 修改对方账号的画像、题目、资料、试卷、备份）；
- 真实 AI 通道的连通性、稳定性与限流行为；
- 云端实际部署的源码 / 题库版本是否与 GitHub main 一致；
- 第三方资源链接是否持续可访问且符合授权；
- 数据备份与恢复是否真正可用。

## 多用户与数据边界说明

- 云端：数据按主站账号隔离，跨账号不可见；服务端鉴权失败时一律关闭（fail-closed）。
- 本地单机：不带头的请求走本机 `data/` 根目录；浏览器之间互不可见仅在本地文件层面成立。
- AI 密钥（自定义模型 Key、中转站 Key）只保存在本地 / 服务端配置，不写入前端学习数据备份。
