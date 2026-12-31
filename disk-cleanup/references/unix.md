# macOS 与 Linux

## 共同盘点

先核实本地挂载和范围，排除网络盘、同步目录、绑定挂载和其他用户。以下用本机下载目录举例。`df -kP "$HOME/Downloads"` 查看目标文件系统余量。macOS 可用 `du -x -k -d 1 "$HOME/Downloads"`，GNU/Linux 可用 `du -x -k --max-depth=1 -- "$HOME/Downloads"`。按当前平台核对选项，不加跟随链接的参数。保留错误提示。`-x` 无法单独排除同设备的绑定挂载。已安装 ncdu 且版本支持时可用 `ncdu --ignore-config -x -rr "$HOME/Downloads"` 禁用删除及打开 shell。不要为了一次扫描安装工具。

若 `du` 数值远小于卷已用量，先检查扫描范围、其他用户、权限盲区、共享存储、快照及正在使用的已删除文件。不要把差额列为可删空间。遇到权限问题保持现有保护，不默认使用 sudo 或申请完全磁盘访问。

## macOS

1. 「系统设置 → 通用 → 储存空间」查看分类和大文件。按需核实旧设备备份、已下载的安装器、媒体离线副本、开发者归档与模拟器。通过对应的管理工具分别选择，保留签名、发布归档、调试符号、设备数据及唯一备份。
2. 检查 iCloud 同步、原件是否完整、是否需要离线。仅获准去掉本地副本时，用适用的「移除下载」功能，避免把云端文件也删掉。不要递归清空 Library、应用容器或照片图库。
3. APFS 卷可能共享容器空间，克隆文件和本地快照会影响回收量。Time Machine 通常会按需回收本地快照。先查备份状态，避免把可清除空间再次计入收益，勿为凑目标默认关备份。

## Linux

1. 区分 `/`、`/home`、`/var` 实际挂载。`df -i` 可排查 inode 耗尽。确认是块空间紧张还是大量小文件用完 inode，分别报告。
2. 对 systemd 系统，用 `journalctl --disk-usage` 看当前能读取的日志量。按留存合规和故障诊断需要讨论保留期。vacuum 只处理归档日志，活动日志可能仍占空间。轮转和清理都属于变更。
3. 识别发行版，用本机包管理器的缓存管理功能。将包下载缓存与已安装包、自动移除依赖、旧内核分开列项。保留当前内核和必要回退，避免直接删除 `/var/lib`、`/boot`、整个 `/tmp` 或用户配置目录。
4. 怀疑文件已删但仍占空间时，可用已安装的 `lsof +L1` 在许可范围核对已取消链接的打开文件，只报告相关进程与大小。需要进程释放句柄时协调正常关闭或维护窗口，避免截断句柄或直接杀进程。涉及容器另查 [应用与数据](data.md)。

## 依据

资料核验日期为 2026-12-30。命令选项按 ncdu 2.6 和 systemd 255 手册核对，使用其他版本时先确认本机帮助。

- [Apple 储存空间建议](https://support.apple.com/zh-cn/guide/mac-help/sysp4ee93ca4/mac) 和 [Time Machine 本地快照](https://support.apple.com/en-us/102154)。
- [ncdu 2.6 手册](https://dev.yorhel.nl/ncdu/man/2_6)、[Linux 挂载表](https://man7.org/linux/man-pages/man5/proc_pid_mountinfo.5.html) 和 [systemd 日志空间口径](https://www.freedesktop.org/software/systemd/man/255/journalctl.html)。
