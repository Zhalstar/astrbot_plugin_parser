<div align="center">

![:name](https://count.getloli.com/@astrbot_plugin_parser?name=astrbot_plugin_parser&theme=minecraft&padding=6&offset=0&align=top&scale=1&pixelated=1&darkmode=auto)

# astrbot_plugin_parser

_✨ 万能解析 ✨_

[![License](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](https://www.gnu.org/licenses/agpl-3.0.html)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-blue.svg)](https://www.python.org/)
[![AstrBot](https://img.shields.io/badge/AstrBot-4.29.4%2B-orange.svg)](https://github.com/Soulter/AstrBot)

</div>

## 📖 介绍

万能解析器致力于解析各大媒体平台的链接，这是当前版本的适配矩阵：

**图例**　✅ 插件已支持 · ❌ 插件未适配 · 🚫 平台无此类内容或功能 · ✅* 需登录态 · ✅† 支持实况图 · — 无需登录

### 视频

| 平台 | 视频 | 图文 | 评论 | 搜索 | 扫码 | 备注 |
| --- | :---: | :---: | :---: | :---: | :---: | --- |
| <img src="views/parser/logos/bilibili.png" width="16" height="16" alt=""> B站 | ✅ | ✅† | ✅ | ✅ | ✅ | 部分高清画质需登录；支持 Toy 互动作品 |
| <img src="views/parser/logos/douyin.png" width="16" height="16" alt=""> 抖音 | ✅ | ✅† | ✅ | ✅* | ✅ | 直播仅展示房间信息 |
| <img src="views/parser/logos/kuaishou.png" width="16" height="16" alt=""> 快手 | ✅ | ✅† | ✅ | ✅* | ✅ | 搜索需网页版登录态，可扫码或填写 Cookie |
| <img src="views/parser/logos/shipinhao.png" width="16" height="16" alt=""> 视频号 | ✅* | ✅* | ❌ | ❌ | ✅ | 短链需腾讯元宝登录态 |
| <img src="views/parser/logos/weishi.png" width="16" height="16" alt=""> 微视 | ✅ | 🚫 | ✅ | ❌ | — | 评论取首批一级回复 |
| <img src="views/parser/logos/hongguo.png" width="16" height="16" alt=""> 红果 | ✅ | 🚫 | ✅ | ❌ | — | 仅限游客可播放的分集 |
| <img src="views/parser/logos/acfun.png" width="16" height="16" alt=""> Acfun | ✅ | ✅ | ✅ | ✅ | — |  |
| <img src="views/parser/logos/tiktok.png" width="16" height="16" alt=""> Tiktok | ✅ | ✅ | ❌ | ❌ | — | 海外抖音 |
| <img src="views/parser/logos/youtube.png" width="16" height="16" alt=""> YouTube | ✅* | ✅ | ✅ | ✅ | 🚫 | 图文支持公开社区帖，部分视频需要 Cookie |

### 社交

| 平台 | 视频 | 图文 | 评论 | 搜索 | 扫码 | 备注 |
| --- | :---: | :---: | :---: | :---: | :---: | --- |
| <img src="views/parser/logos/xiaohongshu.png" width="16" height="16" alt=""> 小红书 | ✅ | ✅† | ✅ | ✅* | ✅ | 搜索图文和视频笔记 |
| <img src="views/parser/logos/weibo.png" width="16" height="16" alt=""> 微博 | ✅ | ✅† | ✅ | ✅ | ✅ | 游客可搜首页，后续页需登录 |
| <img src="views/parser/logos/qzone.png" width="16" height="16" alt=""> QQ空间 | ✅ | ✅ | ✅ | ✅ | — | 按QQ号查说说，通过OneBot自动获取登录态 |
| <img src="views/parser/logos/qqchannel.png" width="16" height="16" alt=""> 腾讯频道 | ✅ | ✅ | ✅ | ✅ | — | 搜索公开帖子 |
| <img src="views/parser/logos/instagram.png" width="16" height="16" alt=""> Instagram | ✅* | ✅* | ❌ | ❌ | ❌ | Stories 需要 Cookie |
| <img src="views/parser/logos/x.png" width="16" height="16" alt=""> X | ✅ | ✅ | ✅ | ❌ | — | 通过 FxTwitter 解析，评论取首批 |
| <img src="views/parser/logos/telegram.png" width="16" height="16" alt=""> Telegram | ✅ | ✅ | ❌ | ❌ | ✅ | [私密链接](PARSERS.md#telegram)默认关闭，需单独开启并登录 |

### 阅读

| 平台 | 视频 | 图文 | 评论 | 搜索 | 扫码 | 备注 |
| --- | :---: | :---: | :---: | :---: | :---: | --- |
| <img src="views/parser/logos/wechat_article.png" width="16" height="16" alt=""> 公众号 | ✅ | ✅ | ❌ | ❌ | — |  |
| <img src="views/parser/logos/fanqie.png" width="16" height="16" alt=""> 番茄小说 | 🚫 | ❌ | ❌ | ❌ | — | 作品与章节信息预览 |
| <img src="views/parser/logos/toutiao.png" width="16" height="16" alt=""> 今日头条 | ✅ | ✅ | ✅ | ✅ | — | 搜索公开图文；仅展示一级评论 |
| <img src="views/parser/logos/csdn.png" width="16" height="16" alt=""> CSDN | 🚫 | ✅ | ✅ | ✅ | ✅ | 支持微信和 CSDN App 扫码登录；仅展示一级评论 |
| <img src="views/parser/logos/cnblogs.png" width="16" height="16" alt=""> 博客园 | ✅ | ✅ | ❌ | ✅* | 🚫 | 搜索反复触发人机验证时可填写 `zzk-captcha` |

### 社区

| 平台 | 视频 | 图文 | 评论 | 搜索 | 扫码 | 备注 |
| --- | :---: | :---: | :---: | :---: | :---: | --- |
| <img src="views/parser/logos/xiaoheihe.png" width="16" height="16" alt=""> 小黑盒 | ✅ | ✅† | ✅ | ❌ | ✅ |  |
| <img src="views/parser/logos/zhihu.png" width="16" height="16" alt=""> 知乎 | ✅ | ✅* | ✅* | ✅* | ✅ | 容易触发风控；搜索需网页版 Cookie |
| <img src="views/parser/logos/tieba.png" width="16" height="16" alt=""> 贴吧 | ✅* | ✅* | ✅* | ✅ | ✅ |  |
| <img src="views/parser/logos/douban.png" width="16" height="16" alt=""> 豆瓣 | 🚫 | ✅ | ✅ | ✅ | — |  |
| <img src="views/parser/logos/nga.png" width="16" height="16" alt=""> NGA | 🚫 | ✅ | ✅ | ✅ | — | 搜索限指定版块近期标题 |
| <img src="views/parser/logos/taptap.png" width="16" height="16" alt=""> TapTap | ✅ | ✅ | ✅ | ✅ | — | 搜索社区动态和视频帖 |
| <img src="views/parser/logos/coolapk.png" width="16" height="16" alt=""> 酷安 | 🚫 | ✅ | ✅ | ❌ | — | 公开动态和评论首屏经酷安 1s 读取 |
| <img src="views/parser/logos/miyoushe.png" width="16" height="16" alt=""> 米游社 | ✅ | ✅ | ✅ | ✅ | — |  |
| <img src="views/parser/logos/hupu.png" width="16" height="16" alt=""> 虎扑 | ✅ | ✅ | ✅ | ✅ | — | |
| <img src="views/parser/logos/linuxdo.png" width="16" height="16" alt=""> LinuxDO | 🚫 | ✅ | ✅ | ✅ | 🚫 | 建议 `curl_cffi>=0.18.0` |
| <img src="views/parser/logos/v2ex.png" width="16" height="16" alt=""> V2EX | 🚫 | ✅ | ✅ | ✅ | — | 搜索经 SoV2EX 索引 |

### 创作

| 平台 | 视频 | 图文 | 评论 | 搜索 | 扫码 | 备注 |
| --- | :---: | :---: | :---: | :---: | :---: | --- |
| <img src="views/parser/logos/allcpp.png" width="16" height="16" alt=""> CPP | 🚫 | ✅ | ✅ | ✅ | ❌ | 一些展品需要登录 |
| <img src="views/parser/logos/pixiv.png" width="16" height="16" alt=""> Pixiv | 🚫 | ✅ | ✅ | ✅ | — | R18 内容已被限制 |
| <img src="views/parser/logos/lofter.png" width="16" height="16" alt=""> 老福特 | ✅ | ✅ | ✅ | ✅ | — | 画师圈子的平台，按标签搜索 |

### 代码

| 平台 | 视频 | 图文 | 评论 | 搜索 | 扫码 | 备注 |
| --- | :---: | :---: | :---: | :---: | :---: | --- |
| <img src="views/parser/logos/github.png" width="16" height="16" alt=""> GitHub | 🚫 | ✅ | ✅ | ✅ | — | 公开仓库、Issue、PR 和 Discussions |
| <img src="views/parser/logos/gitee.png" width="16" height="16" alt=""> Gitee | 🚫 | ✅ | ✅ | ✅ | — | 公开仓库、Issue 和 Pull Request |
| <img src="views/parser/logos/gitlab.png" width="16" height="16" alt=""> GitLab | 🚫 | ✅ | ✅ | ✅ | — | GitLab.com 公开项目、Issue 和 Merge Request |
| <img src="views/parser/logos/cnb.png" width="16" height="16" alt=""> CNB | 🚫 | ✅ | ✅ | ✅ | ✅ | 仅限公开仓库，保留 NPC 作者标识 |

### 商店

| 平台 | 视频 | 图文 | 评论 | 搜索 | 扫码 | 备注 |
| --- | :---: | :---: | :---: | :---: | :---: | --- |
| <img src="views/parser/logos/steam.png" width="16" height="16" alt=""> Steam | ✅ | ✅ | ✅ | ✅ | — | 商店游戏搜索、商店页及玩家评测 |
| <img src="views/parser/logos/wallpaper.png" width="16" height="16" alt=""> Wallpaper | ✅* | ✅ | ✅ | ✅ | ✅ | 创意工坊搜索与预览；本体下载默认关闭，需登录已购账号 |

> 视频和图文按平台可独立分享的内容形态标注。评论指评论区正文解析。搜索指插件的关键词搜索能力。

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

安装后，直接发送已启用平台的链接即可解析。需要启用其他平台或登录时，在 AstrBot 控制台打开「万能解析」→「平台管理」。登录方式依平台而定，可扫码或填写 Cookie。各平台的登录要求见[适配矩阵](#-介绍)。

首次初始化时，适配矩阵中的全部平台默认启用。

| 想调整什么 | 在插件设置里找 |
| --- | --- |
| **哪些会话会自动解析** | 「自动解析」里的白名单、黑名单和「艾特触发」。只想关闭当前会话时，管理员可发送 `关闭解析`。 |
| **多取几条评论或搜索结果** | 「内容采集」。默认请求目标为 5 条一级评论，聊天搜索候选卡每页默认最多展示 18 条。评论设为 `0` 时跳过独立评论请求，聊天也省略评论正文。需要额外请求楼中楼时，再开启「补取楼中楼」。 |
| **聊天里发原媒体还是带信息卡** | 「发送策略」→「单媒体发送方式」。默认「智能发送」，按内容决定是否生成信息卡。想少发消息选「仅发媒体」，想保留更多作品信息选「完整展示」。 |
| **信息卡里的正文图片想单独保存** | 「发送策略」→「附发图片」，默认关闭。开启后，发送信息卡时同时附发正文图片。 |
| **大文件下载不了，或平台需要代理** | 「网络下载」可调整下载限制，默认单个媒体 90 MB、音视频 15 分钟。使用代理时，同时填写「代理地址」并在对应「解析器」中开启「使用代理」。 |
| **想把外语帖子和评论翻成中文** | 「翻译」。默认关闭；先打开「启用翻译」总开关，再选择 AstrBot 已配置的对话提供商（留空使用当前默认主模型）和目标语言。WebUI 可点击「翻译」按需调用模型，信息卡自动翻译可单独开启。密钥沿用该提供商已有配置。 |
| **想让 AI 总结原帖或答疑** | 开启「AI 解读」，在 WebUI 帖子预览中点击「AI 解读」，或发送 `AI解读 <链接> [问题]`。也可引用解析结果后回复 `AI解读 [问题]`，消息或引用里有多个链接时取第一个。未给链接也未引用时，解读当前会话 15 分钟内最近一次成功发送的解析结果。 |

各选项的适用范围和其他设置见插件配置页的提示。平台专属行为见[解析器说明](PARSERS.md)。

## ⌨️ 使用说明

### 命令表

|   指令   |         权限          |        说明        |
| :------: | :-------------------: |  :---------------: |
| `开启解析` |      ADMIN            |     开启当前会话的解析功能      |
| `关闭解析` |      ADMIN            |    关闭当前会话的解析功能      |
| `找片 <关键词>` | 所有人 | 通用搜索依平台顺序试搜 |
| `{平台名}搜索 <关键词>` | 所有人 | 例如 `B站搜索 <关键词>` 只在 B 站搜索 |
| `扫码登录 <平台>` | ADMIN | 例如使用 `扫码登录 小黑盒` 发起登录。 |

带英文字母的平台命令支持原写法和全小写，例如 `GitHub搜索` 和 `github搜索`。

聊天中可发送 `页2`、`页3` 等查看同一平台的其他搜索页。可回复当前页的一个序号，也可用空格分隔多个序号，例如 `3 1 2`。结果按输入顺序发送，重复序号只处理一次。选择时限为 120 秒，超时后候选消息保留。

### WebUI

本插件已支持面板操作，方便使用和快速测试，在 AstrBot 控制台打开「万能解析」插件页即可体验。

<p align="center">
  <img width="43%" alt="WebUI 展示图 1" src="https://github.com/user-attachments/assets/d8a4869d-7f4e-4218-8450-a0ca3202fffb" />
  <img width="54%" alt="WebUI 展示图 2" src="https://github.com/user-attachments/assets/6d4cfd36-9eb5-4070-aa4c-f9c73dceb013" />
</p>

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
   - 开启卡片搜索兜底后，如果卡片没有可用链接但能识别来源和标题，就在来源平台按标题搜索，精确匹配后继续解析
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
   - 生成统一的 `Post` 数据结构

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

- Star 这个项目！（点右上角的星星，感谢支持！）
- 提交 Issue 报告问题
- 提出新功能建议
- 提交 Pull Request 改进代码

新增或维护解析器时，可从文档中获取一些帮助： 
- 开发指南见 [解析器开发指南](DEVELOPMENT.md)
- 代理开发规则见 [AGENTS.md](AGENTS.md)。
- 解析器说明见 [解析器说明](PARSERS.md)。

## 🎉 致谢

- 本项目初始版本改自 [nonebot-plugin-parser](https://github.com/fllesser/nonebot-plugin-parser) 插件，如果想支持 parser 生态，可以给原仓库点个Star!
- 同样感谢 Parser Lite 提供的部分参考。[nonebot-plugin-parser-lite](https://github.com/sokoko-org/nonebot-plugin-parser-lite)

## ⚠️ 注意事项

- 音乐平台解析和点歌可使用插件市场中的聚合点歌插件。它支持网易云音乐、QQ 音乐、酷狗音乐、酷我音乐、汽水音乐和其他多种聚合音源。[astrbot_plugin_music](https://github.com/Zhalstar/astrbot_plugin_music)
- 公共 API 需要 AstrBot 4.30.4 或更新版本，启用「万能解析」后即可使用。 [开发指南](DEVELOPMENT.md#插件-api)
- 如果想第一时间得到反馈的可以来作者的插件反馈群（QQ群）：460973561（不点star不给进）
