# kodi-addons

自用的 Kodi 插件仓库，带 GitHub Pages 自动更新源——安装一次仓库插件，之后所有插件由 Kodi 自动提示更新。  
运行环境：Kodi 20 (Nexus) 及以上（兼容 Kodi 21 内置 Python 3.8）。

## 插件列表

| 插件 | 当前版本 | 说明 |
|---|---|---|
| [plugin.video.uhd](plugin.video.uhd/) | `1.1.1` | Emby 及 Emby 兼容服务器（如 UHD 媒体服务器）客户端 |

## 安装方式

首次安装第三方插件前，请先开启 Kodi：**设置 → 系统 → 附加组件 → 未知来源**。

### 方式一：下载仓库 zip（推荐）

1. 下载 `repository.kodiaddons-*.zip`：[GitHub Releases](https://github.com/zzzwannasleep/kodi-addons/releases) 或 <https://zzzwannasleep.github.io/kodi-addons/>
2. Kodi → 插件 → 从 zip 文件安装 → 选中刚下载的仓库 zip
3. 插件 → **从存储库安装 → Kodi Addons** → 安装需要的插件

> **第 3 步不要跳过。** Kodi 只自动更新从存储库安装的插件；直接手动安装插件 zip 或拷贝到 `addons/` 目录的插件，`origin` 为空，不会收到后续更新推送。插件配置保存在 `addon_data`，升级或重装不会丢失。

### 方式二：在 Kodi 里直接添加文件源

不想先在外部下载 zip，可直接把更新源加为 Kodi 文件源：

1. 设置 → 文件管理器 → 添加源 → `<无>`，路径填写 `https://zzzwannasleep.github.io/kodi-addons/`，命名为 `kodi-addons`
2. 插件 → 从 zip 文件安装 → 选择 `kodi-addons` → `repository.kodiaddons/` → 选中里面的 zip
3. 随后同样进入 **从存储库安装 → Kodi Addons** 安装插件

装完仓库插件后即可删除该文件源，后续更新走仓库内置索引地址。

## 本地校验与开发

```bash
# 静态检查（Python 语法、settings schema、多语言 ID、zip 与索引布局，无需账号）
python tools/check_static.py

# 离线单元测试（零外部依赖，无需服务器凭据）
python -m unittest discover -s tests/plugin.video.uhd -v

# 本地构建可发布的仓库目录与 zip 包
python tools/make_repo.py --out repo
```

发布新版本只需递增对应插件 `addon.xml` 中的 `version` 并推送到 `main`，GitHub Actions 会自动校验、更新 `gh-pages` 仓库索引并发布对应 GitHub Release。
