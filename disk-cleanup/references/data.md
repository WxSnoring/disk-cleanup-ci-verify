# 应用缓存、独立数据与迁移

## 看见 Cache 或旧版本时

先确认应用、实际使用路径和缓存的重建来源。主程序、安装包、运行时、用户资料和下载缓存可能相邻。默认保护账号、密钥、配置、会话、附件、数据库、未同步修改、项目与唯一副本。不能证明可丢弃时列为待查。下面按需选读。

| 范围 | 可以调查 | 特别容易误伤的内容 |
|---|---|---|
| 浏览器、Electron、聊天及网盘 | 优先在应用里选择仅缓存的图片和文件。核对配置档、普通 HTTP 缓存、Code Cache、GPU 缓存及是否运行 | 密码、书签、登录、Cookie、扩展、Local Storage、IndexedDB、Service Worker、离线资料、聊天附件。不能用重置资料替代清缓存 |
| AI 助手与模型 | 旧下载、临时解压、诊断日志、模型管理器列出的版本和共享块 | 会话、技能、认证、记忆、生成物、模型权重和运行环境。Codex 的 `plugins/cache` 可能是已安装插件，`.tmp` 也可能含源码。保留客户端自管数据，勿移动整个工具主目录 |
| IDE、构建与 SDK | 按版本核对下载的 VSIX 包、过期日志、可重建索引、构建输出，优先 SDK 或 IDE 自带管理器 | 已安装扩展、Local History、编辑器恢复副本、项目配置、Gradle 与 Maven 配置、私有制品、签名密钥、模拟器数据和在用的 ADB。IDE 提示「同时清除 Local History」时保持未选 |
| 项目、学习资料、安装包 | 独立安装介质、已验证的冗余副本、确定可重建的产物 | 未提交或被忽略的源码、导出文件、离线依赖、手动补丁、数据库、许可证及唯一环境。版本控制忽略规则不能当删除许可 |

### 配置路径和实际用途不一致

配置只说明应用会往哪里写。先确认当前账户、真实路径、路径各级重定向、是否为应用独占以及用户是否将此处用作长期存储。若 Spotify 的离线位置指向桌面音乐归档，暂停整个候选，即使应用称其为缓存，也不扫描越界目录、不批量清理、不调用该应用的清空按钮。不要以音频类型、文件年龄、配置键名或自动检测结果代替授权。若已查明另有独立缓存，单独列项。

### 开发机器上容易漏掉的占用

下面的路径是排查线索。仅检查已获准的项目或应用，不从单个仓库扩展到用户目录或其他工作区。

| 来源 | 如何定位和验证 | 何时停止 |
|---|---|---|
| Claude Code scratchpad | 某些 macOS 版本或安装环境可见 `/private/tmp/claude-<uid>/<session>/scratchpad`。从当前实例的实际临时路径核对属主、对应会话、活动子代理和最近写入，分别统计已结束与活跃会话。 | 临时区可能含未复制的脚本、导出和工作成果。无法证明已结束、未占用、可重建就保留，不扫其他 UID，不顺手清理会话目录。 |
| Codex checkpoint refs | 在可信且已授权的仓库，用 `git rev-parse --git-common-dir` 确认多工作树共用位置，`git count-objects -vH` 看对象库，`git for-each-ref --format="%(refname)" refs/codex/turn-diffs/` 查找包括 `checkpoints/` 在内的引用。只统计必要信息。 | 分支历史看不到不代表没有引用。引用很小，它保留的对象可能与分支、标签、其他工作树共享。不能将整个 pack 计入可回收量。默认禁止手删 `.git`、删 ref、过期 reflog、强制 gc 或立即 prune，异常引用和路径过长转仓库维护处理。 |
| pnpm 依赖与 store | 先区分项目内 `node_modules/.pnpm`、实际 store 和共享工作区。核对导入模式、文件设备号、ID、链接计数及各级联接点。相同 ID 的硬链接只计一次，克隆可能共享底层数据。 | 只批准项目缓存不能处理全局 store。依赖树内含联接点或链接时停下，不递归删除或进入链接目标，不把安装依赖视作普通可再生缓存。 |

### 开发工具与防反弹

只针对实际使用的工具核实当前版本及目录。常用定位入口有 `npm config get cache`、`python -B -m pip cache dir`、`python -B -m pip cache info`、`uv cache dir`。CLI 可能初始化目录、生成日志或读取项目配置。严格只读时先查已有元数据，避免在不可信仓库运行工具。`npm cache verify` 会回收部分数据，不能当成纯检查。

若用户明确要清理，按 [官方功能核验条件](managed.md) 选择已批准的最小对象。核对离线需求和工具版本的帮助文本。勿手删 uv 内部文件，某些版本的 `uv cache prune` 还影响集中管理的项目环境。清下载缓存可能触发重新下载、重新构建或暂时卡顿。不要把包管理器的全量清空或全部卸载当作默认动作。

若用户明确要求换盘，先区分「改变将来写入位置」「迁移已有数据」「删除旧副本」。记录原设置、来源与作用域，检查目标卷容量、可靠性及访问权限。优先用应用设置，或按版本核对 `npm_config_cache`、`PIP_CACHE_DIR`、`UV_CACHE_DIR` 等单项配置。先在临时进程验证，再按授权持久化，最后用新进程复查真实路径。失败时恢复原值或撤销本次新增设置。旧目录待验证和获准后才处理。不要顺手改全局 TEMP、建目录联接或迁移整份用户资料。

## 两份文件看起来一样

1. 同大小分组，排除同一文件的别名、链接、占位及未下载文件。筛选阶段可用部分哈希缩小范围，不能凭它删除。只对授权比对的本地候选读取内容，不执行文件。
2. 对拟移除和保留的每一对文件比对完整 SHA-256。Windows 可用 `Get-FileHash -LiteralPath $path -Algorithm SHA256`。保持元数据稳定，哈希失败或文件变化就跳过。目录按相对路径生成清单，包含隐藏文件，单列差异、独有文件与不可读项。注意备用数据流、权限和元数据可能另有价值。
3. 查哪一份被项目设置、启动脚本、构建引用、运行进程或安装器依赖。保留权威来源及用户指定路径。相同内容只能证明此时内容相同，原路径仍可能必需。不要擅自替换为硬链接。
4. 只列可移除的独立副本，按真实额外副本计量，保留路径不参与其他删除批次。执行前再次核对双方。哪怕目录内只多一份独有笔记，也不能整树删除。结束后验证保留文件仍存在且内容一致，未运行项目就说明。

## Docker、WSL、虚拟机和 ISO

- 先核对 Docker 上下文属于目标本机，守护进程已在运行时可用 `docker system df -v` 区分共享与独有层，再核对停止的容器、匿名卷、具名卷、绑定目录、项目引用和备份。不要为只读检查启动服务。没有容器引用的卷也可能是唯一数据库。默认禁止 `docker system prune -af --volumes`、`docker volume prune`、`docker compose down -v` 及等效批量操作。不能换参数重试、删数据根或注销发行版来达标。优先列具体可重建对象、依赖和损失，逐项确认。
- 区分宿主机文件实际占用、虚拟盘标称容量和来宾可用量。内部清理后宿主机未必同步收缩。核对当前配置、WSL 注册路径、挂载、进程与磁盘映射。旧 VHDX 即使未注册，也可能保存独有工作流、卷或自建镜像。只在获准且安全时检查内部，无法核实则按可能有独有数据保留。
- 用户说「只留这两台」时，先把名称映射到配置文件和磁盘链，再核对保留虚拟机对基础盘、快照、差分盘、共享资源和 ISO 的引用。把保留链从删除单中剔除。优先用虚拟化软件管理。清理后复核保留链与配置，不擅自启动虚拟机。
- 删除旧环境前明确要保留的内容、是否需备份及不可恢复的损失。单独处理工具里的数据与宿主机文件。无法验证备份就停止依赖该备份的删除。

## 带资料的软件退役或迁移

按用户选择归档的类别做最小化备份。优先使用应用一致性导出。不要擅自复制认证资料到共享目录或云盘。数据库与 `-wal`、`-shm`、日志文件按同一个活动数据集保护，不拆删。运行中的数据库不能只复制主文件就当完整备份。

先复制到独立且有访问限制的目标，再核对覆盖范围、数量、字节数与完整哈希，数据库用产品支持的校验或隔离恢复。字节一致无法证明换机后能解密或登录。要依赖备份删除源时，须先满足用户要求的可恢复性。卸载优先用原管理器，保留其他软件共享的组件与链接目标。确认后再处置旧副本，失败保留原件。

## 依据与进一步核对

资料核验日期为 2026-12-30。核对了 npm CLI v11、pip 26.3.1、uv 和 Docker 的公开文档。后两者的链接指向滚动更新的页面。执行前按本机版本核对缓存清理范围、数据卷和共享层的含义。

- [Czkawka/Krokiet 文件查重方法](https://github.com/qarmin/czkawka/blob/master/instructions/INSTRUCTION_KROKIET.md) 和 [JetBrains 缓存与本地历史选项](https://www.jetbrains.com/help/idea/invalidate-caches.html)。
- [npm 缓存维护](https://docs.npmjs.com/cli/v11/commands/npm-cache)、[pip 缓存命令](https://pip.pypa.io/en/stable/cli/pip_cache/) 与 [uv 缓存及路径](https://docs.astral.sh/uv/concepts/cache/)。
- [Docker 空间明细](https://docs.docker.com/reference/cli/docker/system/df/)、[Docker Desktop 备份](https://docs.docker.com/desktop/settings-and-maintenance/backup-and-restore/)、[WSL 虚拟盘定位](https://learn.microsoft.com/en-us/windows/wsl/disk-space) 与 [SQLite WAL 文件](https://www.sqlite.org/wal.html)。
- [foamzou 的开发机排查经验](https://github.com/foamzou/mac-disk-cleanup/blob/main/SKILL.md)、[Codex 引用案例](https://github.com/openai/codex/issues/37559)、[Git 引用枚举](https://git-scm.com/docs/git-for-each-ref) 与 [pnpm 依赖结构](https://pnpm.io/symlinked-node-modules-structure)。社区案例仅作为识别线索。
- [Spotify 离线目录误判的用户报告](https://www.reddit.com/r/osx/comments/1xzfz4n/cleanmymac_deleted_my_4_gb_personal_music_archive/) 与 [Docker 官方清理范围](https://docs.docker.com/reference/cli/docker/system/prune/)。
