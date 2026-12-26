# 用道元连接 MyLibrary

在运行 MyOpenClaw 的 Mac mini 上做一次配置。之后可从飞书私聊道元查询主题、预览笔记、确认归档。MyLibrary 处理资料、更新索引并保存回执。视频计算在同机的独立 Worker 中执行。道元负责传递请求和展示结果，服务不可用时停止处理。

## 选择模式

| `.env` 中的 `MYLIBRARY_MODE` | 新增能力 | 依赖 |
| --- | --- | --- |
| `off`（默认） | 关闭本次接入 | 首次运行无需 MyLibrary |
| `read` | 查主题、路线和素材 | 库绑定和只读 Drive 授权 |
| `publish` | 增加新建主题、链接和附件归档 | 独立发布授权，停用旧写入口 |
| `video` | 增加视频任务和快读卡 | 独立任务盘，视频还需要模型授权 |

道元聊天由 `hermes` 根网关按 daoyuan profile 服务，所以只给 `hermes` 增加 `mylibrary-read-<实例标识>_access` 内网。`hermes-daoyuan` 只 `sleep infinity`，不挂这个接入。客户端只访问 `https://mylibrary:8766`，宿主不开放端口。共享的 `~/.hermes` 中只添加道元的技能链接。客户端目录只读挂载，启动时复制到 2 MiB 内存盘，凭据只允许运行用户读取。兄弟容器不增加挂载或网络。同一 `hermes` 容器里的其他 profile 与道元共享文件系统，这是 multiplex 的既有软隔离边界。道元无法通过此接入直接访问发布凭据、Worker 网络或 Docker socket。

## 先用样例验证

需要 Python 3.12 或更高版本、OpenSSL、Docker Desktop 和 Compose v2.24 以上。使用本地 Docker socket 和默认构建器。保留原来用于 Hermes 镜像的源码，另备一个干净目录。当前配套版本来自 [MyLibrary #118](https://github.com/iHeadWater/mylibrary/pull/118) 合入后的 `main`（含 [#119](https://github.com/iHeadWater/mylibrary/pull/119)），启动时核对完整提交号和工作区，不自动拉取分支。

```sh
git clone https://github.com/iHeadWater/mylibrary.git "$HOME/code/mylibrary-p4"
cd "$HOME/code/mylibrary-p4"
git switch --detach 7d6ba18c9d56008e3d8a27edb1e28728350dc315
python3 -m scripts.library_service smoke --publish --worker
```

首次构建需要联网，检查使用临时库、模拟私聊和样例快读卡。回到 MyOpenClaw 根目录后，也可以用刚构建的镜像检查真实 Compose 叠加配置与客户端。此测试使用临时网关和另一容器，检查跨用户文件权限、授权、确认和重启回读。

```sh
MYLIBRARY_TEST_DIR="$HOME/code/mylibrary-p4" uv run pytest -q tests/test_mylibrary_docker.py
```

## 首次绑定和只读验收

1. 在宿主准备私有 JSON，示例中的标识需替换。`owner` 是道元应用下本人的飞书 open_id。`marker` 是目标库中唯一的 **.obsidian 子目录**的 Drive ID。核对目标库已有 PC 生成的主题索引。不要经聊天传递配置。
2. 在固定版本的 MyLibrary 根目录执行 `python3 -m scripts.library_service init-drive --binding /private/binding.json`。已有服务目录时先核对绑定，初始化不会覆盖。此前使用过 P1 客户端时参阅[原版升级说明](https://github.com/iHeadWater/mylibrary/blob/7d6ba18c9d56008e3d8a27edb1e28728350dc315/docs/user-guide/library-archive.md)。独立运行或已停止的同名 Compose 项目不会被自动接管。
3. 将单独授权的只读配置保存为 `~/.local/share/mylibrary-read/rclone.conf`，权限 0600。只含一个 `[gdrive]`，使用 `type = drive` 和 `scope = drive.readonly`。服务按次指定 My Drive 根，保留 Zotero 的配置及 `root_folder_id`。

```json
{
  "vault": "research",
  "owner": "FEISHU_OPEN_ID",
  "remote": "gdrive:Documents/Papers/Obsidian",
  "marker": "OBSIDIAN_FOLDER_ID"
}
```

在 MyOpenClaw 的 `.env` 中设置以下三项。填写绝对路径，避免 shell 变量或命令。主人必须只有一个。若 `~/.hermes/.env` 或道元 profile 的 `.env` 中设置了同名身份变量，`FEISHU_ALLOWED_USERS` 应当是这位主人，`HYDROLITAGENT_CAPTURE_OWNER` 应当是对应的 `feishu:<open_id>`。遇到冲突会拒绝接入，请先核对身份配置，不要自动改写其他 profile。

```dotenv
MYLIBRARY_DIR=/Users/USERNAME/code/mylibrary-p4
MYLIBRARY_MODE=read
DAOYUAN_FEISHU_ALLOWED_USERS=FEISHU_OPEN_ID
```

在 MyOpenClaw 根目录执行以下命令。首次会构建服务镜像，随后复用。显式重建使用 `./scripts/start.sh --build`。启用期间通过启动脚本管理主栈，单独运行基础 Compose 的 `up` 会移除道元的附加配置。

```sh
./scripts/start.sh
python3 scripts/mylibrary.py status
```

检查 `query=true` 和主题数量，再开一个飞书私聊会话问道元“现在有哪些 topics”。与 PC 核对标题、标识和自定义目录。服务检查不能代替真实私聊，`live_feishu_verified` 会保持 false。未通过时先检查日志里的错误码。服务准备失败时其他 Agent 仍可启动，禁止改用示例库或在道元本地解析视频。

## 切换发布与视频

1. 先在旧入口完成或取消待确认任务，检查中断上传并备份。确保旧道元进程已经停止。使用 `./scripts/stop.sh` 会停止整个主栈，请选维护窗口。然后执行 `python3 scripts/mylibrary.py retire-legacy`。仅移走道元旧的 `mylibrary-video/app.zip` 和已知旧技能目录，原样保存在 `~/.local/share/myopenclaw-mylibrary/legacy/`。原片、设置、任务、回执及默认 profile 保持原位。有待处理任务、写锁或同名冲突时先处理冲突，勿删除记录。若旧版已归档但仍有 cleanup_pending，先用旧入口的 pc-release 释放对应任务，再停机迁移。
2. 发布需要单独授权的 `~/.local/share/mylibrary-read/publish.conf`，权限 0600，仅含 `[gdrive]`、Drive 后端及对应的授权字段，`scope = drive`。建议使用仅共享目标库的独立账户。更改 scope 文本不能替代 OAuth 授权。同库只保留一个自动发布服务，上传期间避免在 PC 同时编辑相关文件。
3. 设置 `MYLIBRARY_MODE=publish` 并重新启动。用一份小附件验收。先核对预览，再单独发消息确认。核对回执、原文件及索引。服务信任道元网关传来的本人、私聊、线程及消息标识。只能将道元凭据提供给受信进程。
4. 如需视频，宿主在 MyOpenClaw 的私有 `.env` 中准备 `DASHSCOPE_API_KEY`、`DEEPSEEK_API_KEY`。设置 `MYLIBRARY_MODE=video` 后重新启动。在新增 MyLibrary 服务中只有 Worker 启动时接收模型密钥。原 Hermes 的模型配置不变。查看 `status` 中 Worker 的 `status`、`video_configured` 和原因。未配置时仍可查库，Worker 启动失败时尝试仅提供查询。配置可见不能证明付费接口已开通。
5. 真实测试时先查重。本人授权计算后，检查时间点、图注、逐字稿和图文草稿，再单独确认归档。飞书原片须先确认备份和校验。视频平台不可用时报告错误，禁止让道元另行下载、抽帧或转码。

同机 Worker 仍消耗 Mac 资源。宿主预留至少 12 GiB 可用空间。Worker 上限为 2 个 CPU 核、4 GiB 内存，APFS 任务盘最大 8 GiB。镜像和日志另占空间。详见[任务盘和恢复说明](https://github.com/iHeadWater/mylibrary/blob/7d6ba18c9d56008e3d8a27edb1e28728350dc315/scripts/daoyuan_mini.md)。

## 备份与恢复

主栈的常规定时备份不覆盖下列宿主私有目录。这些目录含有令牌、私聊授权信息、任务与媒体，不能直接同步到常规云盘备份。请将它们纳入宿主的加密备份策略，保留原始权限。

1. 先确认没有进行中的任务和发布，运行 `./scripts/stop.sh`，核对已成功停机。停止失败时先处理阻塞任务。不要直接复制运行中的 SQLite 文件。
2. 已启用视频时，确认任务卷无使用者，在宿主卸载 `~/.local/share/mylibrary-mini/disk`。通过受保护的存储快照把 `~/.local/share/mylibrary-read`、`~/.local/share/myopenclaw-mylibrary` 和（如有）`~/.local/share/mylibrary-mini` 一起备份。后者包含原始任务盘映像、卷标识和 Worker 配置。保留对应的源码版本及宿主配置。归档原片和 Obsidian 库需单独备份。
3. 恢复时先停机，保留现状副本。在同一用户下将一致的快照还原到原路径。核对所有者、权限、库标识和镜像。用同一版脚本启动，先核对只读查询和已有回执。若发现同名容器被替换或云端内容已改变，先人工核对差异，不要重放写入或覆盖云端数据。

## 登录恢复和回滚

首次启动生成独立实例标识和归属标签，先写入宿主的 `managed.json` 再创建容器。中断恢复时会核对归属标签。已有容器还会核对记录的容器 ID。配套启动器使用固定项目名，因此只在它的子进程内通过 `scripts/lib/mylibrary-compose/docker` 给两个项目及互联网络追加实例标识。主栈、用户终端和手动运行的 Docker 命令不受影响。不要在同一份数据上再启动独立的 MyLibrary 服务。

- 首次启动成功后，可用 `./scripts/launchd/install-mylibrary.sh --print` 检查 LaunchAgent，去掉参数安装。Mac 登录后需启动 Docker Desktop。恢复脚本限时等待 Docker、调用原启动器检查任务盘，再接入道元。不会自动接管从未启动或已显式停止的服务。移除用 `./scripts/launchd/install-mylibrary.sh --remove`。
- 配置和技能发生变化时，Compose 通过内容摘要识别需要更新的道元容器。请保留固定版本源码和路径。避免在有任务或未完成发布时切换模式、升级或停止。出现 `PENDING_PUBLICATION`、`WRITER_BUSY` 或 `WORKER_BUSY` 时，先核对并用原服务恢复任务，保留任务盘和发布日志。同模式恢复只会尝试启动原来停止的容器，不替用户重新提交。若收到 UNMANAGED_SERVICE 或 RECOVERY_REQUIRED，请核对同名项目及原容器 ID，不要删除托管记录或直接启动第二套发布服务。
- 降级到 `read` 或关闭为 `off` 后重新执行 `./scripts/start.sh`，再核对 `status`。只停止托管的 MyLibrary 服务，不清理卷。需要恢复旧入口时保持 `off`，停止主栈，确认不再有其他写入口，执行 `python3 scripts/mylibrary.py restore-legacy`，再启动主栈。目标位置已有文件时会拒绝覆盖。
