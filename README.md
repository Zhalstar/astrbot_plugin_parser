
<div align="center">

![:name](https://count.getloli.com/@astrbot_plugin_parser?name=astrbot_plugin_parser&theme=minecraft&padding=6&offset=0&align=top&scale=1&pixelated=1&darkmode=auto)

# astrbot_plugin_parser

_✨ 万能解析 ✨_

[![License](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](https://www.gnu.org/licenses/agpl-3.0.html)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-blue.svg)](https://www.python.org/)
[![AstrBot](https://img.shields.io/badge/AstrBot-4.29.4%2B-orange.svg)](https://github.com/Soulter/AstrBot)

</div>

## 📖 介绍

万能解析器致力于解析各大媒体平台的链接，这是插件当前版本内置解析器的适配矩阵：

| 平台 | 视频 | 图文 | 搜索 | 登录 | 备注 |
| --- | :---: | :---: | :---: | :---: | --- |
| B站 | ✅ | ✅ | ✅ | ✅ | 多 P 可指定分 P；番剧仅展示简介 |
| 抖音 | ✅ | ✅ | ✅ | ✅ | 登录时不一定可用；直播仅展示房间信息 |
| 快手 | ✅ | ✅ | ❌ | ❌ |  |
| 小红书 | ✅ | ✅ | ❌ | ✅ | 登录后可消除水印 |
| 小黑盒 | ✅ | ✅ | ❌ | ✅ |  |
| 微博 | ✅ | ✅ | ❌ | ✅ |  |
| 知乎 | ✅ | ✅ | ❌ | ✅ | 登录时不一定可用 |
| QQ空间 | ✅ | ✅ | ❌ | ❌ | 通过 OneBot 获取 Cookie |
| 微信视频号 | ✅ | ❌ | ❌ | ✅ | 短链需腾讯元宝登录态 |
| 微信公众号 | ❌ | ✅ | ❌ | ❌ |  |
| 腾讯频道 | ✅ | ✅ | ❌ | ❌ | 支持公开帖子直链和 QQ 分享卡片 |
| 贴吧 | ✅ | ✅ | ❌ | ✅ | 仅解析首帖 |
| 番茄小说 | ❌ | ❌ | ❌ | ❌ | 仅展示作品信息和封面 |
| V2EX | ❌ | ✅ | ❌ | ❌ | 仅主帖 |
| 虎扑 | ✅ | ✅ | ❌ | ❌ | 仅主帖 |
| 博客园 | ❌ | ✅ | ❌ | ❌ |  |
| 今日头条 | ✅ | ✅ | ❌ | ❌ |  |
| 豆瓣 | ❌ | ❌ | ❌ | ❌ | 电影、图书条目预览 |
| Acfun | ✅ | ✅ | ✅ | ❌ |  |
| CPP | ❌ | ✅ | ❌ | ❌ | 未登录的展品仅返回封面 |
| Pixiv | ❌ | ✅ | ❌ | ❌ | R18 内容已被限制 |
| NGA | ❌ | ✅ | ❌ | ❌ | 登录可见内容需要 Cookie |
| Steam | ✅ | ✅ | ❌ | ❌ | 商店页 |
| CSDN | ❌ | ✅ | ❌ | ❌ |  |
| GitHub | ❌ | ❌ | ❌ | ❌ | 仅预览公开仓库主页 |
| Gitee | ❌ | ❌ | ❌ | ❌ | 公开仓库和 Issue 预览 |
| GitLab | ❌ | ❌ | ❌ | ❌ | GitLab.com 公开项目和 Issue 预览 |
| Tiktok | ✅ | ✅ | ❌ | ❌ | 海外抖音 |
| Instagram | ✅ | ✅ | ❌ | ❌ |  |
| X | ✅ | ✅ | ❌ | ❌ | 前身名为 Twitter |
| YouTube | ✅ | ❌ | ❌ | ❌ |  |
| Metube | ✅ | ❌ | ❌ | ❌ | 需独立服务；启用后接管YouTube视频路由 |

本插件目标：凡是链接皆可解析！尽请期待更新（如果可以,请提交PR）

已有配置的实例可在插件设置的「解析器」列表中添加新平台。登录列表示扫码登录能力。

---

## 🎨 效果图

插件默认启用 PIL 实现的通用媒体卡片渲染，效果图如下

<div align="center">

<img src="https://raw.githubusercontent.com/fllesser/nonebot-plugin-parser/refs/heads/resources/resources/renderdamine/video.png" width="160" />
<img src="https://raw.githubusercontent.com/fllesser/nonebot-plugin-parser/refs/heads/resources/resources/renderdamine/9_pic.png" width="160" />
<img src="https://raw.githubusercontent.com/fllesser/nonebot-plugin-parser/refs/heads/resources/resources/renderdamine/4_pic.png" width="160" />
<img src="https://raw.githubusercontent.com/fllesser/nonebot-plugin-parser/refs/heads/resources/resources/renderdamine/repost_video.png" width="160" />
<img src="https://raw.githubusercontent.com/fllesser/nonebot-plugin-parser/refs/heads/resources/resources/renderdamine/repost_2_pic.png" width="160" />

</div>

---

## 💿 安装

直接在astrbot的插件市场搜索`万能解析`，点击安装，等待完成即可

## ⚙️ 配置

首次初始化默认启用 B 站、抖音、快手、小红书、小黑盒、微博、知乎、微信公众号和 GitHub。其他平台可在 AstrBot 插件设置的「解析器」列表中按需启用，保存后重新加载插件。

## ⌨️ 使用说明

### 命令表

|   指令   |         权限          |        说明        |
| :------: | :-------------------: |  :---------------: |
| `开启解析` |      ADMIN            |     开启当前会话的解析功能      |
| `关闭解析` |      ADMIN            |    关闭当前会话的解析功能      |
| `找片 <关键词>、B站找片 <关键词>、抖音找片 <关键词>、A站找片 <关键词>` | 所有人 | 通用搜索依平台顺序试搜，使用首个有结果平台的候选批次；平台专属命令只搜索指定平台，输入序号选择结果，等待时间由 search 配置 |
| `解析登录 <平台>` | ADMIN | 使用 `解析登录 B站` 或 `解析登录 小黑盒` 发起扫码登录。 |

B 站、小黑盒、抖音、小红书、微博、知乎、贴吧和微信视频号支持扫码登录。管理员可点击解析器 WebUI 顶栏的扫码图标打开「平台登录」，再点击对应平台卡片上的二维码图标，也可通过 `解析登录 <平台>` 发起。面板列出全部平台，关闭的平台会标明「未启用」。支持凭据检测的卡片上可点击盾牌图标进行检测。微信视频号使用微信扫码授权腾讯元宝。扫码成功后，插件会把当前凭据保存到 AstrBot 原生插件设置中该平台的 `cookies` 字段，并在下一次解析时使用。你也可以在原生插件设置里填写或替换 Cookie，清空该字段即可清除本地登录态。

平台列表可查看凭据状态，并检测 B 站、小黑盒、抖音、小红书、微博、知乎和贴吧的登录态。平台要求人机或设备验证时，先在官方应用或网页完成验证，再重新发起扫码。YouTube、TikTok 和 Instagram 的 `cookies` 字段可以粘贴 Netscape Cookie 文件的内容，插件会为下载器生成所需文件。

如果平台没有向插件下发扫码所需的浏览器标识，可在原生插件设置里填写官网浏览器已经取得的值。小红书使用 `a1=值`，知乎使用 `x-du-bid=值`。也可以从官网完成登录后直接填写完整的 Cookie。

部分平台解析和扫码流程参考了 MIT 许可的 astrbot_plugin_multi_parser。 [第三方许可](LICENSE.multi-parser)

- 平台名可用显示名或内部名称，可忽略大小写。
- 搜索功能仅支持搜索的平台可用，搜索功能适配情况见上方适配矩阵。


## 插件 API

插件实例通过 parser_api 提供版本化接口，当前版本为 1。其他插件可以通过 context.get_registered_star("astrbot_plugin_parser") 获取 StarMetadata 中的插件实例并访问 parser_api。

API 包含 searchable_platforms()、`search(query, platform="")`、`search_detailed()`、`parse(url)`、`send_result(event, result)`和 `parse_and_send(event, url)`。省略 platform 时会按配置顺序回退到首个有结果的平台；search_detailed() 同时返回命中平台和已尝试平台。

### WebUI

本插件已支持面板操作，方便使用和快速测试，在 AstrBot 控制台打开「万能解析器」插件页即可体验。输入链接、分享文案或作品编号后可解析内容；选择支持搜索的平台并输入关键词后，可搜索视频等内容并通过卡片选择结果，选中后沿用该平台的解析流程预览媒体。支持搜索的平台见上方适配矩阵。

---

## 🧠 插件工作流程

当插件运行后，每一条消息的处理流程如下：

1. **消息接收**  
   监听所有消息事件，获取消息链与原始文本内容  
   - 支持普通文本、链接、卡片（Json 组件）

2. **基础过滤**  
   - 跳过已被禁用的会话  
   - 跳过空消息  
   - 若消息首段为 `@` 且目标不是本 Bot，则不解析

3. **链接提取与匹配**  
   - 若为卡片消息，先从 Json 中提取 URL  
   - 使用「关键词 + 正则」双重匹配，定位对应解析器  
   - 未匹配到解析规则则直接退出

4. **仲裁判定（Emoji Like Arbiter）**  
   - 仅在 `aiocqhttp` 平台生效  
   - 通过固定表情进行 Bot 间仲裁  
   - 未胜出的 Bot 自动放弃解析

5. **防抖判定（Link Debouncer）**  
   - 对同一会话内的相同链接进行时间窗口限制  
   - 命中防抖规则则跳过解析，避免短时间重复处理

6. **内容解析**  
   - 调用对应平台解析器获取媒体信息  
   - 生成统一的 `ParseResult` 数据结构

7. **媒体下载与消息构建**  
   - 下载视频 / 图片 / 音频 / 文件  
   - 根据配置决定音频发送方式  
   - 可按配置提示下载失败项

8. **卡片渲染（可选）**  
   - 在非简洁模式或无直传媒体时生成媒体卡片  
   - 使用 PIL 渲染并缓存图片

9. **消息合并与发送**  
    - 当消息段数量超过阈值时自动合并为转发消息  
    - 最终将结果发送到对应会话

---

## 🧩 扩展

新增或维护解析器时，可从开发指南查看代码示例、注册与配置步骤、平台登录接口和测试写法。 [解析器开发指南](DEVELOPMENT.md)

## 🎉 致谢

本项目初始版本改自 [nonebot-plugin-parser](https://github.com/fllesser/nonebot-plugin-parser) 插件，如果想支持 parser 生态，可以给原仓库点个Star!

Steam、V2EX、虎扑、博客园、今日头条、豆瓣、CSDN、Gitee、GitLab 的公开内容解析参考了 [astrbot_plugin_media_parser](https://github.com/drdon1234/astrbot_plugin_media_parser)。


