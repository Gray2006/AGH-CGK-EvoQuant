# EVO Desktop 与 EVO Server · 长期模拟研究

本功能属于 v0.13.0 之后的开发构建。请使用本次构建的代码或离线包。已发布的 v0.13.0 不含此服务。一个本地工作区保存一个计划，默认停用。桌面和 VPS 各自使用本机工作区，不自动同步。需要不间断运行时只让 VPS 负责该计划。不要经网络文件系统共享 SQLite。

## 桌面

在源码目录使用 Python 3.11+ 安装 `python -m pip install -e ".[studio]"`，启动 `evoquant-studio`。Windows 需要 WebView2。离线包中的 Wheel 也可安装，另需 pywebview 6.x 和可用的图形环境。

1. 进入 EVO Desktop → CGK → 启用长期模拟研究。选择一份可信、固定路径的 JSON。用合成样例时，可复制 financial_shadow_synthetic.json 到单独的测试目录。
2. 设置检查间隔（10 至 86400 秒，默认 300）及训练内探索预算（0 至 3）。启用即授权程序在今后启动时继续读取该路径的新版本。本机工作区会保存绝对路径，请保护工作区写权限。
3. 打开「长期模拟研究管理」，选择查看状态、最近报告或停用。查看状态时注意最近检查时间和数据时间。最近报告是上次成功结果，失败时不会覆盖。关掉桌面后本机轮询停止，重开恢复。停用保留历史。模型暂停只能由人工在原持续监控入口复核。
4. 同一台机器同时启动桌面和命令行时，只有指向相同工作区才共享计划。不要把同一个计划复制到两台机器上同时当主节点。

## 数据提供方

输入遵循 [金融认知影子研究契约](FINANCIAL_COGNITION.md)。外部数据提供方须按授权将新快照写到同目录临时文件，写完后原子替换 JSON。只追加新时间点，保持旧行、训练切分、成本、来源、周期和标的不变，同步更新 as_of 和 matures_at。工作进程不下载行情、不读取交易账户。静态样例只会成功运行一轮。检查间隔与行情周期相互独立，检查延迟及数据新鲜度需单独监控。

最大片段为 10000 个观察点且 JSON 不超过 2 MiB。到达上限前归档旧工作区，用新工作区和经复核的新训练区间重新配置；不得把重复时间段视作新验证。历史追加常触发留出重叠，此时仍监控，但不再进行当轮探索。更换标的需重新启用，修改同一标的历史会被原监控拒绝。

## Linux VPS 首次部署

下例用于全新、运行 systemd 的服务器。解压开发包并进入包含 SHA256SUMS.txt 的目录。以管理员身份执行，需有 python3（3.11+）、venv、runuser 和 systemd。请避免覆盖同名服务和已有环境。离线包不需要交易密钥。

```bash
set -eu
sha256sum -c SHA256SUMS.txt
test ! -e /opt/evo-shadow
test ! -e /etc/systemd/system/evo-shadow.service
test ! -e /var/lib/evo-shadow
useradd --system --user-group --home-dir /var/lib/evo-shadow --shell /usr/sbin/nologin evo-shadow
install -d -m 0755 /opt/evo-shadow
python3 -m venv /opt/evo-shadow/venv
/opt/evo-shadow/venv/bin/python -m pip install --no-index ./*.whl
install -d -m 0700 -o evo-shadow -g evo-shadow /var/lib/evo-shadow
install -m 0644 evo-shadow.service /etc/systemd/system/evo-shadow.service
systemd-analyze verify /etc/systemd/system/evo-shadow.service
systemctl daemon-reload
systemctl enable --now evo-shadow.service
```

为实际数据源准备独立目录，例如 /srv/evo-feed，由数据提供方写入，evo-shadow 用户只需读取权限。避免放入 /home 或 /tmp，服务隔离了这些目录。确认行情文件就绪后执行以下命令。服务空闲时最多约 30 秒发现新配置。

```bash
cd /var/lib/evo-shadow
research_service() {
    runuser -u evo-shadow -- /opt/evo-shadow/venv/bin/python -m evoquant shadow-service "$1" --workspace /var/lib/evo-shadow "${@:2}"
}
research_service enable --input /srv/evo-feed/shadow.json --interval 300 --budget 3
research_service status
journalctl -u evo-shadow.service -n 30 --no-pager
```

首次成功后用 `research_service latest` 查看完整 JSON。需要立即检查时可用 `research_service tick`，它仍遵循下次到期时间。用 `research_service disable` 停用任务；用 `systemctl disable --now evo-shadow.service` 同时停止守护进程和开机启动。若服务异常退出，systemd 会尝试重启。服务采用独立用户和私有网络，不监听任何端口。

## 运维与恢复

- status 中 checked、completed、next 为 Unix 秒。scheduled 表示等待执行，completed 表示成功，unchanged 表示内容未变化，retry 表示失败退避，disabled 表示已停用。状态是持久记录，不能单独证明进程存活。结合 systemctl is-active、日志和 checked 判断。
- 失败后按间隔的 2、4、8、16、32 倍重试，最长一天。排查文件权限、JSON、快照时间和账本一致性。修复后重新启用可重新排期。无效输入不会解除暂停或清空上次成功报告。
- 同一工作区通过 SQLite 写锁串行领取任务。监控及登记在一个事务内，调度检查点另行提交。两次提交之间崩溃可能重新计算，重复回执不会再次登记。停用需等当前事务结束。
- 服务仅保留一份最近成功报告，研究账本会随实验增长。定期停服备份整个 studio2-managed 目录，检查磁盘余量。升级前先停服备份，使用新虚拟环境完成演练后再切换。不要删除单个账本来消除暂停。

## 快速部署预览包

仅在可信的 Linux 离线部署包内执行。先以普通用户运行 `bash install-shadow.sh check`，脚本校验包内文件、创建临时环境、离线安装 Wheel 并查询空计划状态，结束后清理临时环境。校验和可发现损坏，不能证明发布者身份。

首次部署可用 `sudo bash install-shadow.sh install` 替代上文首次部署代码块。脚本要求全新的 systemd 主机环境，拒绝已有同名账户、服务和目录。服务开机自启，研究计划仍默认关闭，按上文配置授权的本地输入。脚本不会启用联网下载或摘要定时器。安装中途失败时可能留有目录或账户，先查看日志并核查现场，避免删除历史工作区。

## Windows 安装预览构建

在包含本次源码的分支手动运行 GitHub Actions 的 Studio 2 Windows package validation。仅该工作流直接手动运行时会生成 evoquant-setup-preview 附件，不发布到 Release。要求 Windows x64 和 WebView2。安装器使用当前用户权限，开始菜单入口为 EvoQuant Desktop Preview。安装到 %LOCALAPPDATA%\Programs\EvoQuantPreview，工作区在 %LOCALAPPDATA%\EvoQuantPreview\runs，卸载保留工作区。正式便携版继续使用原工作区。预览安装器未签名。

## 中断恢复及去重验收

桌面「自主学习」中的「长期模拟研究管理」显示本机计划状态。完成轮次按当前计划累计，重复跳过、累计检查失败和恢复次数从统计起点开始计算。连续多次失败后首次成功检查只算一次恢复，即使行情没有变化。计划停用后再次启用同一路径和相同研究范围，保留上次成功输入的摘要。修改预算仅影响有新数据的下一轮。切换输入路径或研究范围会开始新计划。远程摘要仍沿用原格式，仅显示已有字段。

服务进程在同一事务内提交研究登记、监控记录、最新报告和计划状态。三个数据库应保存在本地磁盘同一工作区，使用默认回滚日志。执行研究时不接受预写日志模式。运行中不要复制单个数据库作为完整备份。

运行 `python checkpoint_recovery.py` 在临时目录中模拟研究计算完成、服务状态尚未保存时终止子进程，检查两本研究账后重试。运行 `python worker_recovery.py` 检查提交后进程重启。两项演练使用合成数据，不验证硬件断电、系统服务自启动或远程连续可用性。
