# Windows 系统盘和数据盘

## 先看来源，再选入口

- **禁止直接递归删目录。** Windows PowerShell 5.1 下要防范 [pnpm 目录内联接点造成越界删除的事故报告](https://github.com/PowerShell/PowerShell/issues/26913)。`-LiteralPath` 仅限定参数路径，不能保证递归时跳过下级联接点。即使目录名为 Temp、Cache 或 `node_modules`，也必须按 [复核流程](review.md) 区分普通文件和重解析点。发现联接点时拒绝整树处理，不进入、不删除、不调用会递归该树的替代工具。
- 用「设置 → 系统 → 存储」看分类、临时文件和清理建议，逐项展开确认。其他卷也要按实际安装库、下载位置、游戏库和项目位置检查。安装在 D 盘的软件仍可能把用户配置、索引、更新包或共享组件放在 C 盘。不要把整个 AppData、ProgramData、用户目录或软件安装树当成缓存。
- 只读阶段不要点击执行清理、启用存储感知、启动安装器或运行维护命令。系统建议中的下载、回收站、云文件、以前的 Windows 安装分别判断。用户要定期治理时再商定频率、范围与例外，保留下载和云端离线需求，说明如何关闭。
- 如果可用空间短时间下降，先查更新暂存、崩溃转储、应用临时解压、同步下载、构建产物与虚拟盘的变化。若刚清又涨，定位写入者和保留策略。只查必要路径与版本，避免导出全量进程命令行或注册表。

## 按对象选动作

| 对象 | 可核实的证据与处理边界 |
|---|---|
| 普通临时目录、日志、大型转储 | 区分任务遗留、正在安装、应用恢复文件与仍需排障的记录。核对所属应用、最近写入、保留天数和活动进程。年龄只做筛选，不能按后缀整盘删除。 |
| 更新包、软件旧版本 | 核对安装位置、当前进程可执行路径、实际加载模块、更新器状态和回滚依赖。版本号最大或当前未运行都不足以判旧。独立安装包要区别便携程序、离线介质、授权安装源。优先用官方清理或卸载程序。 |
| 更新、传递优化、着色器、驱动 | 在系统「临时文件」或厂商工具中选择匹配类别，解释可能重新下载或重新编译。避免手删更新数据库、驱动仓库、安装修复缓存，避免停服务。 |
| `Windows.old`、升级暂存 | 除回退能力外，还可能保存旧账户的桌面、下载、浏览器资料与数据库。只清升级残留的许可不足以覆盖受保护数据。先确认备份和回退取舍，再用系统「以前的 Windows 安装」等匹配入口。若入口无法保留指定资料，停止该项。 |
| WinSxS、Installer、WindowsApps、Package Cache | 保护组件库、MSI 修复源、应用和依赖。WinSxS 含共享硬链接。需要深查时管理员可用 `Dism.exe /Online /Cleanup-Image /AnalyzeComponentStore` 查看分析，可能产生维护日志，严格零写入时不用。只在单独授权后按系统建议维护，不使用不可逆的重置基线选项。 |
| `pagefile.sys`、`hiberfil.sys`、还原点 | 保持系统管理。分页影响提交上限和崩溃转储，休眠调整会影响休眠和快速启动，移除还原点会失去恢复能力。禁止直接删系统文件。仅在明确要求时单独评估容量、功能损失、回退配置与重启时机。核对实际运行状态及新配置，不能将待重启的数值算作已释放。 |
| OneDrive 等同步目录 | 先看同步状态、是否固定离线、是否存在本机独有或冲突文件。用户只想释放本机空间时，对已完成同步且允许取消离线的项目用客户端「释放空间」。直接删除可能同步到其他设备。不要为统计而下载或哈希占位文件。 |
| 数据盘上的游戏和媒体 | 识别安装库、创意工坊、模组、截图、游戏存档、已购离线下载和播放缓存。使用平台的移动安装库或缓存管理，保留用户内容。 |
| 回收站 | 分卷、分账户列出大小与可恢复性。清空前明确覆盖范围和丧失恢复的后果。若只允许指定文件，不能用会清整卷或所有卷的操作。 |

## Windows 核对来源

资料核验日期为 2026-12-30。DISM 分析选项按 Windows 11 文档核对，其他系统版本应检查对应的工具帮助和存储设置。

- [微软磁盘清理建议与升级回退](https://support.microsoft.com/en-gb/windows/experience/storage-filemanagement/free-up-drive-space-in-windows) 和 [存储感知的作用范围](https://support.microsoft.com/en-us/windows/experience/storage-filemanagement/manage-drive-space-with-storage-sense)。
- [微软组件库大小说明](https://learn.microsoft.com/en-us/windows-hardware/manufacture/desktop/determine-the-actual-size-of-the-winsxs-folder) 和 [分页文件用途](https://learn.microsoft.com/en-us/windows/client-management/introduction-page-file)。
- [OneDrive 文件按需使用](https://support.microsoft.com/en-us/onedrive/save-disk-space-with-onedrive-files-on-demand-for-windows) 说明了仅联机与删除的区别。
