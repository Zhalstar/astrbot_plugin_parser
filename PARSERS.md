# 解析器索引

各节记录平台支持的内容、解析流程中的特殊行为和维护入口。功能矩阵见 [README.md](README.md)。链接样例统一维护在 [cases.toml](tests/parsers/cases.toml)，由 [test_cases.py](tests/parsers/test_cases.py) 覆盖。

B 站、抖音、快手、视频号、AcFun、TikTok、小红书、微博、Instagram、X、豆瓣、TapTap 、米游社、CPP、Pixiv、老福特和QQ 空间支持识别各自来源中的相册、轮播或独立附件批次。图集条目保留来源顺序，正文中的内嵌插图保留原位置。

B 站、微博、X 和知乎展开平台随主帖返回的转发和引用链，按顺序保留各帖的正文、媒体和嵌入作品。

新增解析器时，单独添加一个二级标题，写明支持范围、实现入口和相关测试。平台行为变化时，同步更新对应章节及受影响的用户说明。

## B站

视频、分 P、番剧、直播、动态、专栏、图文、Toy 互动作品和稍后再看。裸 BV/AV 号可解析，裸 BV 默认选第 1 P。分 P 只从目标链接读取，避免误用同一消息另一条链接的参数。部分高清画质需登录。登录后可读取当前分 P 的 AI 总结。专栏保留正文与图片的原始顺序，收藏夹条目保留封面和简介，视频标题使用 Markdown 链接。支持视频搜索。

Toy 互动作品从 `bilibili.com/toy/<slug>` 页面读取作品 ID，再请求公开详情接口返回标题、封面、作者、发布时间、游玩量和互动数据，并在正文附上「在 B 站玩一玩」链接。

动态内嵌视频以 `relation="embed"` 的帖子引用保存在正文中。视频评论和播放量归入视频帖子，动态自身的评论总数取动态统计。视频的投币数和弹幕数保存在平台专有统计中。

WebUI 的视频、动态和图文评论优先按 B 站返回的偏移量续页。只有首批明确提示还有下一页却未提供偏移量时，才尝试 B 站的页码接口。接口表示结束时停止续页。作品评论统计多于实际返回内容时，WebUI 提示仅提供首批评论。重复评论只显示一次，平台要求登录时会显示提示。

评论接口确认 UP 主回复过一级评论时，聊天和 WebUI 显示「作者回复过」。

实现见 [bilibili/](core/parsers/bilibili/)。测试见 [解析](tests/parsers/bilibili/test_parser.py)、[登录](tests/parsers/bilibili/test_login.py)、[搜索](tests/parsers/bilibili/test_search.py)。

## 抖音

视频、普通笔记、图集和直播间。直播间预览显示开播状态，以及平台提供的观看人数和封面。视频探测失败时可回退到页面播放地址。图集保留静图和实况照片的原始顺序及平台提供的共享配乐。聊天发送时可把实况片段和配乐合为视频。静图按原顺序发送，配乐随解析结果保留。WebUI 按原顺序预览静图和实况片段。搜索需要抖音登录态，可在平台管理使用抖音 App 扫码登录，扫码确认后自动保存登录 Cookie；未配置或缺少有效 Cookie、登录态失效或被抖音以非零状态码/登录提示拒绝时，明确提示先在平台管理配置 Cookie 或扫码登录，触发平台安全验证时提示需要完成验证，重试耗尽后的接口或网络异常提示搜索失败，不再显示为无搜索结果。扫码登录通过抖音网页版协议创建二维码并轮询状态，二维码直接解码接口返回的 Base64 图片并按平台有效期展示（剩余有效期限制在 0–180 秒），请求自动生成网页版签名；轮询区分已拒绝与已过期终态并分别给出对应提示，验证等待结束后按当前时间延长二维码有效期而非累加旧截止时间。扫码确认后若平台发起二次身份验证，优先在登录弹窗内使用短信验证码验证（显示脱敏手机号、接收 6 位数字验证码并支持重新发送），验证通过后沿用当前二维码会话继续完成登录，无短信验证方式时保留刷脸二维码后备；没有可用验证方式或流程失败时提示稍后重试或手工配置 Cookies。评论正文的普通表情从公开目录读取，`[图片表情]` 使用对应评论返回的贴纸地址，在原位置独立成行。WebUI 支持点击放大和播放动图，表情不可用时保留原标记。

公开详情接口与分享页可能把未披露的播放量返回为 `0`。播放量优先使用已取得的正数，只有零值或缺失时视为未知。点赞、收藏和分享量保留接口原值。

视频时长将来源的毫秒转换为秒。分享页缺少时长时，使用作品详情返回的时长。

WebUI 按抖音返回的游标续载一级评论。聊天和 WebUI 显示「作者赞过」「作者回复过」，并保留一级评论接口附带的楼中楼。

实现见 [douyin/](core/parsers/douyin/)。测试见 [解析](tests/parsers/douyin/test_parser.py)、[直播](tests/parsers/douyin/test_live.py)、[登录](tests/parsers/douyin/test_login.py)、[搜索](tests/parsers/douyin/test_search.py)。

## 快手

视频、图文和实况照片。覆盖移动分享域名、Gifshow 链接及实况照片图集，图集保留原始顺序和平台提供的可用配乐来源。搜索需要快手网页版 Cookie，可通过网页扫码登录或手工填写 Cookie。扫码登录先申请二维码，扫码后在手机端确认，再回调换取 `kuaishou.server.webday7` 网页会话并刷新站点票据；取码、轮询和回调请求均按网页版协议生成 `__NS_hxfalcon` 签名（表单内容参与签名）。登录态通过 GraphQL `userInfoQuery` 校验。二维码约 60 秒有效，触发平台人机或设备验证时当前流程无法继续，可稍后重试或手工填写 Cookie。评论和楼中楼的表情通过免登录表情目录解析，找不到贴纸或图片加载失败时显示原标记。

实现见 [kuaishou/](core/parsers/kuaishou/)。测试见 [解析](tests/parsers/kuaishou/test_parser.py)、[搜索](tests/parsers/kuaishou/test_search.py)、[扫码登录](tests/parsers/kuaishou/test_login.py)。

## 视频号

视频和图片帖。分享短链先获取预览参数再读作品数据。短链访问需要腾讯元宝登录态，扫码登录流程由该平台模块提供。

点赞和转发量作为帖子互动统计展示。预览接口返回 `1.2万` 等缩写时，保留原文供统计区展示。

实现见 [shipinhao/](core/parsers/shipinhao/)。测试见 [解析](tests/parsers/shipinhao/test_parser.py)、[登录](tests/parsers/shipinhao/test_login.py)。

## 微视

微视分享短链和分享页中的视频。

通过分享页的评论接口免登录读取首批一级评论、评论总数和评论者头像。启用评论请求后保留接口返回的整批评论，接口不可用时仍可解析视频。

实现见 [weishi.py](core/parsers/weishi.py)。测试见 [解析](tests/parsers/test_weishi.py)。

## 红果

免登录识别 `novelquickapp.com/s/` 分享短链、`video-animation-share` 与 `video-detail-share` 分享页，以及 `hongguoduanju.com/detail?series_id=…` 和 `/player/系列ID/分集ID`。详情链接和未指定分集的分享页默认第一集。App 分享的 `vid` 无法匹配官网列表时，解析官网第一集。

从官网详情页读取剧名、简介、封面、演员、发布时间、总集数和公开分集列表，展示指定集的序号及总集数，并附官网播放链接。分集链接沿用官网给出的数字或 `v1_` 分集 ID。指定分集在官网的游客可看范围内，且该集播放页确认允许免登录播放时，读取官网游客播放器返回的视频。取流失败时继续展示剧集资料和播放链接。

信息卡展示红果 Logo 和当前分集的官网播放链接。官网提供演职员资料时，卡片显示首位演员的昵称和头像，其他演员列在正文中。

解析结果保留剧集标签、备案号、全剧评分与热度。播放页提供分集简介、海报、画幅、点赞和评论时，按指定集采集。收藏数沿用官网的全剧口径。评论保留页面内嵌的首批结果，通过官网表情图还原 `[鼓掌]` 等标记。整剧短评单独存放，热度与播放量分别处理。

可在「平台管理」手填并保存红果网页版 Cookie。剧集解析目前使用官网公开页面。

已有配置若缺少红果条目，可在插件设置的「解析器」列表中添加。

实现见 [hongguo.py](core/parsers/hongguo.py)。测试见 [解析](tests/parsers/test_hongguo.py)。

## Acfun

视频稿件和社区动态，支持关键词搜索。稿件页可提供视频播放列表，动态重复图片只保留一份。启用评论预览后，通过网页接口免登录读取首批一级评论、评论总数和评论者头像，请求失败时仍可解析正文。评论者头像优先读取 `headUrl`，其次尝试 `userHeadImgInfo` 中的缩略图。接口返回 `deviceModel` 时，评论预览会显示设备型号。评论中的 AcFun 表情使用免登录表情包目录解析，找不到图片或图片加载失败时显示原标记。

WebUI 按页码续载视频和动态的一级评论。

实现见 [acfun.py](core/parsers/acfun.py)。测试见 [解析](tests/parsers/test_acfun.py)。

## TikTok

视频和照片集。照片短链落地后使用图文接口，视频优先使用 H.264 来源。

实现见 [tiktok.py](core/parsers/tiktok.py)。测试见 [解析](tests/parsers/test_tiktok.py)。

## YouTube

YouTube 视频链接由 yt-dlp 解析，请求沿用 yt-dlp 的默认 `User-Agent`。结果保留视频、封面、时长及提取器提供的章节和字幕轨。字幕按需下载，视频下载时检查时长限制。部分视频需要 Cookie。

要启用解析或配置 Cookie，请在插件页的「平台管理」中找到 `YouTube`。

公开社区帖（`youtube.com/post/...`）通过公开页面获取正文、作者、图片及页面提供的互动数。多张图片按原顺序组成图集。启用评论采集后，通过页面提供的游标读取首批一级评论及回复数，WebUI 可继续加载后续评论。

yt-dlp 请求成功结束后，插件保存服务端下发的 Cookie 更新，后续视频解析、下载和评论请求复用该会话。手动修改或清空配置中的 Cookie 会替换已保存的会话。YouTube 要求重新登录时，仍需提供有效的 Cookie。

使用 yt-dlp 预览热门评论，支持普通视频和 Shorts，无需 YouTube Data API Key。`collection.max_comments` 控制采集的一级评论数，设为 `0` 时跳过。开启 `collection.fetch_comment_replies` 后补取楼中楼，每条一级评论请求最多 3 条回复。视频评论总数沿用视频元数据，评论关闭或采集失败时仍可解析视频。WebUI 可查看采集到的评论预览。

支持按关键词搜索视频，每页最多 20 条，无需登录；搜索只返回视频结果，不含 Shorts、频道和播放列表。候选提供标题、作者、封面、时长、播放量和摘要，选中后按视频链接解析。 播放量支持万、亿和 K/M/B 等缩写；合作视频保留作者显示名称，仅在该名称对应单一频道时附带频道链接。

实现见 [youtube.py](core/parsers/youtube.py)。测试见 [解析](tests/parsers/test_youtube.py) 和 [搜索](tests/parsers/test_youtube_search.py)。

## 小红书

视频笔记、图文笔记和实况照片。覆盖分享短链及 `.cn` 短链，登录通过扫码流程接入。

正文和视频简介使用 `tagList` 还原已知话题。有话题链接或可识别的话题 ID 时生成链接，只有名称时显示 `#话题名`。

笔记的点赞、收藏和分享量支持带千位分隔符的整数以及 `K`、`M`、`B`、`万`、`亿` 缩写。缩写按平台显示值换算为整数，原始字符串按 `Post` 字段名存入 `Post.approximate_counts`。`999+` 等下限计数只保留原始字符串，供信息卡和 WebUI 按平台原样展示。

在「平台管理」登录小红书后，发送 `小红书搜索 <关键词>`，或在 WebUI 选择小红书，搜索图文和视频笔记。搜索按页请求，只展示笔记，不包含用户和推荐词。选中后再读取正文和媒体。登录态失效时请重新登录；平台要求额外验证时，请先在官网完成验证。

实现见 [xiaohongshu/](core/parsers/xiaohongshu/)。测试见 [解析](tests/parsers/xiaohongshu/test_parser.py)、[登录](tests/parsers/xiaohongshu/test_login.py)、[搜索](tests/parsers/xiaohongshu/test_search.py)。

## 小黑盒

社区帖子与游戏页，帖子 HTML 正文转成 Markdown，并按原文顺序混排图片、实况照片和视频。游戏页保留解析到的各个不同视频。评论和回复中的内置表情按网页端图集映射恢复为行内贴图，未知表情和加载失败的贴图保留原文字标记。登录态由平台模块处理。

WebUI 按页码续载帖子评论，每页保留接口自带的楼中楼。

实现见 [xiaoheihe/](core/parsers/xiaoheihe/)。测试见 [解析](tests/parsers/xiaoheihe/test_parser.py)。

## 微博

微博、转发、长文、文章、视频和实况照片。游客会话可搜索首页，后续搜索页需要登录。微博状态和文章正文保留 HTTP(S) 链接，状态正文省略链接内的装饰图标。文章的 HTML 正文转成 Markdown，图片保留原位置和替代文本。评论和回复保留官方表情在原 HTML 中的位置，文章评论的纯文本表情标记通过公开表情目录解析。图片不可用时显示替代文字。评论会显示接口提供的属地和博主点赞，头像优先使用高清图。

实现见 [weibo/](core/parsers/weibo/)。测试见 [解析](tests/parsers/weibo/test_parser.py)、[登录](tests/parsers/weibo/test_login.py)、[搜索](tests/parsers/weibo/test_search.py)。

## 腾讯频道

频道公开帖子和分享卡片，帖子内容可包含多段视频和音频。作者头像随公开帖子详情加载。

使用游客会话读取公开帖的首批一级评论、评论总数和同批返回的楼中楼回复。一级评论按全局「评论请求数量」请求，设为 `0` 时跳过评论请求。评论接口不可用时仍可解析帖子。

评论和回复中的 QQ 系统表情按编号从腾讯 CDN 加载，在 WebUI 中行内显示。图片不可用时显示 `[表情]`。

支持免登录按关键词搜索全站公开帖子。聊天可使用 `腾讯频道搜索 <关键词>`，WebUI 可选择腾讯频道搜索。选中候选后通过公开帖子链接解析，封面按需加载。

实现见 [qqchannel/](core/parsers/qqchannel/)。测试见 [解析、搜索与卡片路由](tests/parsers/qqchannel/test_parser.py)。

## Instagram

视频、Reels 和轮播帖，轮播媒体保留原始顺序。Stories 需要 Cookie。

实现见 [instagram.py](core/parsers/instagram.py)。测试见 [解析](tests/parsers/test_instagram.py)。

## X

X/Twitter 文字、媒体和引用帖通过 FxTwitter 的线程接口免登录解析。正文使用 Markdown，保留原有格式，并在原位置为可见网址添加行内链接。引用帖保留原帖配图。接口只返回引用帖的不可用标记和 ID 时，在引用区显示原帖地址。启用评论请求后，从会话接口读取首批一级评论。评论只省略接口标为正文范围之外的开头回复提及，保留正文内的 @。主帖、引用帖和回复各自使用接口提供的原文语言标签。

实现见 [x.py](core/parsers/x.py)。测试见 [解析](tests/parsers/test_x.py)。

## 知乎

问题、回答、专栏和想法。问题页保留完整问题详情和首条回答，想法保留响应附带的引用链。正文中的引用、列表和代码块按 Markdown 渲染。页面截断或访问失败时，部分内容会回退到 API。文章和评论可能需要登录，也容易触发风控。赞同和收藏通过帖子的结构化统计字段展示。

WebUI 按知乎返回的续页位置加载文章、回答和问题的一级评论。

支持需要登录的关键词搜索。使用 `知乎搜索 <关键词>` 或在插件 WebUI 选择知乎，复用平台配置的知乎网页版 Cookie 请求 `search_v3` 接口。请求会使用 Cookie 中的 `d_c0` 生成 `x-zse-96` 签名，因此需填写包含 `d_c0` 的完整网页版 Cookie；缺少 `d_c0` 时会提示重新配置。候选按接口顺序去重，包含回答、文章、问题和想法，提供标题、摘要、作者、封面、发布时间和互动数；选中后按对应链接解析。

扫码登录先读取登录页、申请匿名设备标识（`/udid`）和登录票据，再携带 `_xsrf`（`x-xsrftoken`）及 `x-zse-96` 签名创建二维码并轮询状态。知乎触发人机或设备验证时，可直接在插件页的登录弹窗内完成安全验证，验证通过后自动继续生成二维码并轮询；触发 IP/账号硬封禁时会提示原因，请求被平台限流时单独提示稍后重试。

实现见 [zhihu/](core/parsers/zhihu/)。测试见 [解析](tests/parsers/zhihu/test_parser.py)、[登录](tests/parsers/zhihu/test_login.py)、[搜索](tests/parsers/zhihu/test_search.py)。

## 贴吧

主题首帖、图片和视频。首帖 HTML 转成 Markdown，保留各张图片、各段视频与正文的相对顺序。连续两张及以上的贴吧上传图片在原位置组成图集，支持逐张下载，单张插图仍保留在正文原位置。帖子详情读取楼主头像、用户 ID、公开主页、发布时间、客户端和首楼点赞量，所属吧的名称和 ID 分别记录在 `Post.extra` 的 `forum_name` 和 `forum_id`。登录相关逻辑独立放在 `login.py`。

启用评论采集时，读取未筛选的回复总数和首页楼层，支持按原页码继续加载。回复总数沿用贴吧页面的口径，包含楼中楼。每条楼层回复保留头像、帖子 ID、发布时间、客户端和楼中楼数量。只看楼主时返回筛选后的回复楼层，评论总数留空。

支持免登录搜索公开帖子。使用 `贴吧搜索 <关键词>` 或在插件 WebUI 选择贴吧，按「搜索请求数量」向接口请求候选并保留返回的整批结果。候选提供标题、摘要、作者、封面、时长、播放量和互动数，选中后按帖子链接解析；解析沿用现有的登录要求。

实现见 [tieba/](core/parsers/tieba/)。测试见 [解析](tests/parsers/tieba/test_parser.py)、[登录](tests/parsers/tieba/test_login.py)、[搜索](tests/parsers/tieba/test_search.py)。

## 豆瓣

支持电影和图书条目、公开小组帖。小组帖正文转成 Markdown，内嵌图片保留原位置，横排相册补在正文后。

搜索分别请求电影和图书的免登录 `subject_suggest` 接口，两类候选交替排列。接口返回的建议一次展示。一个接口失败时仍可返回另一类候选，选中后复用条目解析。

小组帖的 WebUI 评论按普通评论的偏移量续载。热门评论随首批展示。

实现见 [douban.py](core/parsers/douban.py)。测试见 [解析与搜索](tests/parsers/test_douban.py)。

## NGA

公开主题支持免登录预览首帖、图片和回帖。启用评论请求后，按链接的 `page` 参数读取整页回帖，省略时读取第 1 页，并保留同批返回的楼中楼。回帖接口不可用时仍展示首帖。回帖和楼中楼按需加载公开头像，匿名或无可用头像时展示占位。

使用 `NGA搜索 魔兽` 或在 WebUI 选择 NGA 搜索。默认检查艾泽拉斯议事厅（`fid=7`）前 3 页的帖子标题。用 `NGA搜索 fid:<版块ID> <关键词>` 切换版块，WebUI 的搜索框也支持 `fid:<版块ID> <关键词>`。

WebUI 从链接指向的回帖页继续向后加载。

实现见 [nga.py](core/parsers/nga.py)。测试见 [解析](tests/parsers/test_nga.py)。

## TapTap

动态图文、评论和探索区视频。动态的标题块、列表项和分隔线用 Markdown 表达。内嵌图片按正文顺序保留，附件补入正文中未出现的图片。接口单独提供的置顶视频可解析为 HLS。评论和回复中的站内表情随文字行内显示，图片不可用时显示表情文字，正文和附件重复返回的评论配图只展示一次。

支持免登录搜索社区动态和视频帖。搜索候选沿用 TapTap 返回的顺序，选中后预览动态正文、媒体和评论。封面按需加载。

评论和回复中以普通文字返回的 `[表情_…]` 标记使用 TapTap 网页端内置表情映射，未知标记保留原文。

实现见 [taptap.py](core/parsers/taptap.py)。测试见 [解析与搜索](tests/parsers/test_taptap.py)。

## 酷安

支持酷安官网、移动分享域名和酷安 1s 的 `/feed/<ID>` 动态链接。从酷安 1s 读取公开正文、配图和作者，结果链接指向酷安原帖。评论请求读取首屏，保留其中的楼中楼。采集数量设为 `0` 时跳过评论页，评论页不可访问时仍返回主帖。

支持关键词搜索公开动态。通过酷安 Android App 的 `GET /v6/search` 按页读取约 20 条候选，使用内置 v3 应用令牌与客户端请求头，匿名请求不发送登录 Cookie。固定页返回整页并按动态 ID 去重，候选包含标题、摘要、作者、封面、发布时间和互动数，选中后仍按动态链接走酷安 1s 详情解析。v3 令牌依赖从 APK `libauth.so` 提取的 930 字节骨架和当前时间戳；客户端升级或接口风控变化导致 403/567 时需重新提取并更新常量。搜索不按请求条数裁剪，聊天按配置展示，WebUI 整页追加。

评论和楼中楼中的内置表情按分享页提供的官方图片地址还原。识别或加载失败时保留原文字。楼中楼包含明确标记为原帖作者的回复时，聊天和 WebUI 在一级评论显示「作者回复过」。作者回复没有独立头像时，复用原帖头像。
酷安 1s 只提供被回复用户的信息。被回复的用户名与本楼作者一致时，聊天和 WebUI 省略重复的回复对象。

已有配置若缺少酷安条目，可在插件设置的「解析器」列表中添加。

实现见 [coolapk.py](core/parsers/coolapk.py)。测试见 [解析](tests/parsers/test_coolapk.py) 和 [搜索](tests/parsers/test_coolapk_search.py)。

## 米游社

公开图文帖、视频帖、移动分享页及原神千星奇域关卡。图文帖的 HTML 正文转成 Markdown，图片保留原位置，省略图片遮罩上的“超链图片”提示。评论和楼中楼的文字表情通过米游社公开表情目录还原为行内图片，识别或加载失败时显示原文。

通过网页 `/post/wapi/searchPosts` 接口免登录搜索各分区的公开帖子，按平台顺序展示结果。使用 `米游社搜索 <关键词>` 或在插件 WebUI 选择米游社，选中候选后即可预览帖子。

WebUI 使用接口返回的续页位置加载评论，并保留同批返回的楼中楼。

实现见 [miyoushe.py](core/parsers/miyoushe.py)。测试见 [解析与搜索](tests/parsers/test_miyoushe.py)。

## 虎扑

支持桌面、移动端和分享链接，从页面数据读取主帖和发帖作者头像。主帖 HTML 转成 Markdown。聊天发送遵循插件的「渲染信息卡」设置，头像不可用时卡片显示占位图。启用评论请求后，通过移动端接口按配置请求首批回帖，并保留实际返回的评论和回复。

通过移动网页的 `/api/v2/search2` 接口免登录搜索公开帖子。使用 `虎扑搜索 <关键词>` 或在插件 WebUI 选择虎扑，选中候选后可预览主帖。

WebUI 按移动端接口的评分顺序继续加载回帖。

实现见 [hupu.py](core/parsers/hupu.py)。测试见 [主帖解析与搜索](tests/parsers/test_hupu.py)。

## Linux DO

Discourse 主题首帖和随主题返回的跟帖。首帖 HTML 转成 Markdown，保留引用、代码块、表格和 HTTP(S) 链接。主题 JSON 提供头像时，插件会读取首帖作者和跟帖作者的头像。主站的 `/user_avatar/` 链接由展示端按需从 `cdn.ldstatic.com` 加载。部分内容会报告登录或验证要求。

支持 `LinuxDO搜索 <关键词>` 搜索公开主题：读取 Discourse `/search.json` 固定每页 50 条的结果（接口最多 10 页），按接口页码返回去重后的整页有效候选，候选提供标题、摘要、作者头像、发布时间和回复数，链接统一为 `https://linux.do/t/topic/{topic_id}` 并复用主题解析。搜索接口无需账号登录；Linux DO 主题与搜索 JSON 请求会按当前 `curl_cffi` 的 `BrowserType` 实际支持列表动态过滤并轮换浏览器 TLS 指纹重试（兼容 `curl_cffi 0.14` 与 `0.18`，不会调用不支持的指纹；依赖声明仅保留 `curl_cffi>=0.13.0` 下限、不设版本上限），以缓解 Cloudflare Managed Challenge（主题接口通常可免 Cookie 通过；`/search.json` 可能持续被挑战）。当 `/search.json` 在全部指纹重试后仍返回挑战且请求为第 1 页时，搜索会回退请求 `/search/query.json?term={关键词}` 并沿用相同的指纹轮换、响应归一化和私密主题过滤；该快速搜索端点当前只返回约前 5 条匹配且忽略 `page`/`per_page`/`limit`，不支持翻页，插件会记住该关键词的回退状态（300 秒）并在后续页直接返回空列表以结束前端自动翻页，避免第 2 页再次验证失败显示错误。仍触发网页验证或登录要求时，分别提示完成验证或在平台配置中填写有效 Cookie（含 `cf_clearance`）以及获取 Cookie 时浏览器的 User-Agent。搜索请求只携带 Cloudflare 验证相关 Cookie，不发送账号会话 Cookie，并过滤 `private_message` 与不可见主题，仅返回公开主题。

实现见 [linuxdo.py](core/parsers/linuxdo.py)。测试见 [解析](tests/parsers/test_linuxdo.py)、[搜索](tests/parsers/test_linuxdo_search.py)。

## V2EX

默认使用插件配置的代理访问公开主题。通过 topics API 读取内容，将已渲染的 HTML 转成 Markdown，并保留 HTTP(S) 链接。响应缺少可用 HTML 时保留纯文本正文。

公开主题的评论通过 V1 `replies/show.json` 接口免登录读取。接口一次返回一批回复，插件按源顺序保留其中的文字和图片，评论总数使用主帖报告的回复数。聊天按「内容采集」中的评论数设置展示，设为 `0` 时跳过独立评论请求。评论接口不可用时仍返回主帖。

主帖作者和评论者头像取自 V1 的 `member` 数据。主帖也记录作者 ID、公开主页、简介及主题修改时间。评论保持平铺。评论以 `@用户名 #楼层` 开头，且楼层对应的用户名吻合时，记录被回复的评论 ID 和用户名。

关键词搜索通过 SoV2EX 社区索引的公开搜索接口读取公开主题，免登录，每页最多 50 条。候选提供标题、作者、摘要（最多 200 字符）、发布时间和回复数，选中后按主题链接解析；搜索不额外请求主题正文。

实现见 [v2ex.py](core/parsers/v2ex.py)。测试见 [解析](tests/parsers/test_v2ex.py)、[搜索](tests/parsers/test_v2ex_search.py)。

## CPP

展品和作品页，支持 `icp.red` 短链。图文作品转为 Markdown 并保留内嵌图片的位置。试阅接口拒绝访问时回退到展品封面，未登录时仅返回公开可用内容。

支持免登录搜索公开展品和后花园图文，两类接口分别按搜索请求数量的一半向上取整请求，候选交替展示。公开图文按「评论请求数量」请求一级评论。开启「补取楼中楼」时，预览回复不足的楼层会额外请求最多五条回复。解析器保留实际返回的评论和回复。

实现见 [allcpp.py](core/parsers/allcpp.py)。测试见 [解析与搜索](tests/parsers/test_allcpp.py)。

## Pixiv

插画、漫画、小说和标签搜索。插画和漫画的原图按页收录为图集，单页作品也走图集附件逻辑，聊天发送时保留原图。小说正文保留接口返回的原文及分页、注音、跳转等标记。R18 内容受插件限制。

启用「补取楼中楼」时，在首批一级评论的请求数量范围内，为有回复的评论另取首批楼中楼。

WebUI 按接口返回的续页标记加载插画、漫画和小说的一级评论。

实现见 [pixiv.py](core/parsers/pixiv.py)。测试见 [解析与搜索](tests/parsers/test_pixiv.py)。

## 老福特

支持公开文字帖、图片帖、MP4 视频帖和 `s.lofter.com/-s/` 分享短链。正文转为 Markdown，保留原文链接和内嵌图片的位置，独立附件按接口顺序追加。视频保留平台提供的封面和时长。评论读取首批热门和普通评论，并保留响应自带的楼中楼和表情。

支持免登录按标签搜索公开帖子，例如 `老福特搜索 插画`。候选按平台顺序返回，封面按需加载，选中后读取原帖正文和媒体。

实现见 [lofter.py](core/parsers/lofter.py)。测试见 [解析](tests/parsers/test_lofter.py)。

## 公众号

公众号文章、图片帖和含视频的帖子。文章封面排在正文前，已出现在正文中的封面原样保留。文章正文用 Markdown 保留引用、代码块和表格，图片和视频按原文顺序保留。视频加载时按清晰度、时长和大小配置选择可用版本，超限时预览仍保留视频条目。验证跳转会报告访问验证要求。

图片帖提取配文中的可见文字和换行，原图按相册顺序随信息卡发送。文章和图片帖会采集页面提供的公众号头像。

实现见 [wechat_article.py](core/parsers/wechat_article.py)。测试见 [解析](tests/parsers/test_wechat_article.py)。

## 番茄小说

公开作品页展示简介、封面、作者头像、分类、完结状态、字数和章节数，首章与最新章链接作为 Markdown 正文展示。公开章节页展示章节标题、所属作品、作者、字数及发布日期，并以 Markdown 链接附上作品主页。

可在「平台管理」手填番茄小说网页版 Cookie。作品和章节预览通过公开页面获取。

实现见 [fanqie/](core/parsers/fanqie/)。测试见 [解析](tests/parsers/fanqie/test_parser.py)。

## 今日头条

公开文章、分享短链和视频。富文本正文转成 Markdown，只有纯文本的微头条按原文展示。视频解析从页面数据中读取播放地址。

通过网页 `/article/v2/tab_comments/` 接口免登录获取公开文章、微头条和视频的首批一级评论及评论者头像。按「评论请求数量」请求一级评论，接口不可用时继续展示正文和媒体。

WebUI 通过头条移动网页的公开表情目录将 `[捂脸]` 等评论标记还原为行内图片。未识别或加载失败时显示原标记。

WebUI 按接口返回的原始条目推进偏移量，接口明示结束或返回空页时停止。

支持免登录搜索公开图文文章。使用 `今日头条搜索 <关键词>` 或在插件 WebUI 选择今日头条，按页请求移动搜索页的图文结果并保留返回的整批条目，每页最多 10 条。候选提供标题、摘要、作者、封面、发布时间、阅读量和互动数，选中后按文章链接解析。

实现见 [toutiao.py](core/parsers/toutiao.py)。测试见 [解析](tests/parsers/test_toutiao.py)、[搜索](tests/parsers/test_toutiao_search.py)。

## CSDN

支持免登录搜索公开博客文章，候选按 CSDN 的顺序展示。聊天可用 `CSDN搜索 <关键词>`，WebUI 可选择 CSDN 后搜索。

适配矩阵中的视频项按 CSDN 学院下线后的内容范围标注。直播和回放归入直播内容。

公开博客文章。正文保留 HTTP(S) 链接。代码块保留网页标注的语言、缩进和换行，按正文中的原始顺序显示。

带单行表头的普通表格按正文顺序展示。WebUI 支持横向滚动。长文达到阈值时发送 Markdown 文件。

通过网页评论接口免登录获取首批公开一级评论、评论总数和评论者头像。按「评论请求数量」请求一级评论，接口不可用时仍展示正文。

WebUI 按页码续载公开一级评论。

支持在平台管理的扫码登录弹窗中选择「微信登录」或「CSDN App 登录」并扫描对应二维码（也可在插件配置中设置默认登录方式）。微信登录使用微信扫一扫，CSDN App 登录使用 App「我的」左上角「扫一扫」。登录成功后自动保存 Cookie，并在搜索、文章和评论请求中携带登录态。

实现见 [csdn/](core/parsers/csdn/)。测试见 [解析与搜索](tests/parsers/test_csdn.py)、[扫码登录](tests/parsers/csdn/test_login.py) 和 [代码块与表格在线用例](tests/parsers/cases.toml)。

## 博客园

公开博客文章。正文保留标题层级、段落内的粗体和 HTTP(S) 链接。WebUI 和聊天信息卡保留代码的缩进和换行，并显示行内公式和独立公式的 LaTeX 源码。长文达到阈值时发送 Markdown 文件。

带单行表头的普通表格按正文顺序显示，WebUI 支持横向滚动。表格在信息卡中保持完整，超过单页时单独出图。

正文内嵌的 WebM 和 MP4 直链按原文顺序显示。支持博客园和 Gitee 的直链，下载时检查跳转目标并沿用插件的大小限制。

支持 `博客园搜索 <关键词>` 搜索公开文章：优先通过博客园官方搜索页（实际请求 `zzkx.cnblogs.com/s/blogpost`）读取每页约 10 条的整页有效候选，提供标题、摘要、作者及主页、发布时间、推荐数、评论数和浏览量；链接规范为 `/p/`、`/articles/` 或 `/archive/` 文章地址并复用现有文章解析。官方搜索页使用 `curl_cffi` 按当前版本支持的 `BrowserType` 动态轮换浏览器 TLS 指纹重试，仅发送 `zzk-captcha` 验证 Cookie（不发送其他账号 Cookie）；若全部指纹仍返回人机验证页，会自动回退到 360 搜索的 `site:cnblogs.com` 站点索引读取公开文章，过滤为规范博客园文章链接（标题、摘要、作者和日期可用，推荐/评论/浏览计数为空）。两者仍要求验证时才提示人机验证，可在博客园平台配置中填写浏览器完成验证后的 `zzk-captcha`（可选填写对应的 `User-Agent`），选中候选后可预览文章。

作者头像从公开文章列表的前三页按博客地址匹配。列表里有该作者的头像时，预览会显示头像。

实现见 [cnblogs.py](core/parsers/cnblogs.py)。测试见 [解析与搜索](tests/parsers/test_cnblogs.py)。

## GitHub

公开仓库搜索、仓库主页预览，以及公开 Issue、Pull Request 和 Discussions 解析。候选只保留仓库标识、完整仓库名和链接。解析仓库主页时读取 GitHub 生成的 Open Graph 预览图，智能发送直接发送这张图。

Issue 和 Pull Request 通过 GitHub 匿名 REST API 读取正文、作者、时间、点赞和评论。正文与评论中的 Markdown 图片按阅读顺序提取，仅下载 GitHub 归属域名下的图片。Pull Request 同时采集一般评论、审查结论（如 APPROVED、CHANGES_REQUESTED）和行内代码审查评论；行内评论附带文件路径和行号，并保留楼中楼回复。评论通过 API 分页继续加载。匿名 API 限流或请求失败时，Issue 和 Pull Request 会自动回退到公开页面解析正文与页面已加载评论。

Discussions 直接读取公开页面中的标题、主帖图文以及页面已加载的评论和楼中楼回复，并记录页面报告的一级评论总数；页面未加载的更多评论不会额外请求。

GitHub、Gitee 和 GitLab 仅匹配单独发送的链接，支持查询参数和锚点。

实现见 [github.py](core/parsers/github.py)。测试见 [仓库、Issue、PR 与 Discussions 解析](tests/parsers/test_github.py)。

## Gitee

支持公开仓库搜索、仓库预览，以及公开 Issue 和 Pull Request 解析。关键词搜索通过网页搜索接口查找仓库，遇到 HTTP 405 时重试同一查询。仓库星标数进入收藏量字段，仓库简介显示来源提供的语言、许可证和 Fork 数。

Issue 和 Pull Request 通过 Gitee 匿名 API 核对仓库归属与可见性，读取正文、作者、发布时间和更新时间。正文及评论中的图片按原文顺序提取，媒体下载限制在平台允许的域名内。Pull Request 展示 API 提供的审查通过人数，普通评论和行内评论使用同一个分页接口，行内评论显示文件路径、可用行号和解决状态。

Issue 和 Pull Request 的 API 评论支持在 WebUI 继续加载。第一页按「内容采集」的评论条数请求，设为 0 时跳过。回复和根评论在同一页时显示为楼中楼，跨页回复保留回复对象信息。首批评论请求失败时，保留正文并尝试读取公开网页提供的评论。网页只返回部分评论时，显示评论预览。

详情 API 限流时，改读无需登录的 Gitee 公共网页，通过仓库页头的公开图标或 GVP 开源项目徽标确认可见性。仓库读取简介和星标，Issue 和 Pull Request 读取正文和网页提供的评论。Issue 作者栏缺少头像时，尝试从同页参与者列表获取该作者的头像。

实现见 [gitee.py](core/parsers/gitee.py)。测试见 [解析与搜索](tests/parsers/test_gitee.py)。

## GitLab

通过免登录的 GitLab.com Projects API 搜索公开项目，结果按星标数降序排列。项目星标数进入收藏量字段，项目简介显示来源提供的 Fork 数。支持嵌套命名空间下的公开项目、Issue、Issue 类型的 Work Item 和 Merge Request，并排除机密条目。

Issue 和 Merge Request 从匿名 REST API 获取原始标题、Markdown 正文、作者、时间、点赞和评论总数。正文及评论图片按原文顺序提取，支持 GitLab 项目下的相对上传链接。正文中的原帖锚点和以 `/` 开头的站内路径会补全为 GitLab 链接。审批接口可用时，Merge Request 展示审批人数。

评论通过 GitLab 网页的公开讨论接口获取，WebUI 可用平台提供的游标继续加载。保留讨论串回复、行内评论的文件路径和解决状态，并显示新行号或删除行的旧行号。评论接口不可用时仍展示正文。

实现见 [gitlab.py](core/parsers/gitlab.py)。测试见 [解析与搜索](tests/parsers/test_gitlab.py)。

## CNB

支持公开仓库主页、Issue 和 Pull Request 链接解析。仓库链接形如 `https://cnb.cool/{repo}`，允许仓库路径包含多级分组及查询参数、锚点；Issue/Pull Request 链接形如 `https://cnb.cool/{repo}/-/issues/{number}` 或 `https://cnb.cool/{repo}/-/pulls/{number}`，也可带 `files/commits/changes/checks` 子路径、查询参数或锚点；均仅匹配单独发送的链接。仓库主页通过 `GET /{repo}` 携带 `Accept: application/vnd.cnb.web+json` 读取 `path`、`description`、`visibility_level`、`star_count`、`fork_count`、`languages`、`license`、创建/更新时间和作者（仓库路径第一段），标题使用仓库路径，`star_count` 映射为收藏数，语言、许可证和 Fork 数写入扩展信息。仅公开仓库允许解析，私有仓库（`Private`/`Internal`）和密钥仓库（`Secret`）即使配置了登录 Cookie 也会在请求详情接口前直接拒绝解析；匿名访问私有仓库返回 404，无权访问的 Issue 返回 403 时会视为内容不可用。仓库主页同样执行可见性校验：没有 Cookie 时只接受 API 返回的 `Public`；配置了 Cookie 时先读取同一网页的 HTML（`Accept: text/html,application/xhtml+xml`）并用 `__NEXT_DATA__` 的 `slugVisibility` 确认可见性，再请求仓库 API，API 返回 `visibility_level` 时校验其与页面可见性一致；仅 `Public` 允许继续，`Private`/`Internal` 抛出 `ContentUnavailableError`（`私有仓库不允许解析`），`Secret` 抛出 `ContentUnavailableError`（`密钥仓库不允许解析`），未知可见性 fail-closed 拒绝；可见性校验只在 CNB 解析器模块内完成。

支持 `CNB搜索 <关键词>` 或在插件 WebUI 选择 CNB 免登录搜索公开仓库、Issue 和 Pull Request。搜索请求 `GET /search`，携带 `Accept: application/json`，参数 `key`、`type`（`repo` / `issue` / `pull_request`）、`page`、`page_size`、`scope=public`，按仓库、Issue、Pull Request 的顺序请求，三类结果按配置的搜索请求数量平分向上取整（单类最多 50 条）并交替排列；网页无结果时接口 `results` 为 `null`，按空列表处理。搜索请求不携带登录 Cookie，并额外过滤非公开可见性条目：仓库结果过滤 `visibility_level` 非 `Public` 的条目，Issue/Pull Request 结果过滤 `repo_visibility_level` 非 `Public` 的条目，密钥仓库、私有仓库和未知可见性结果均不会进入候选列表；仓库候选提供标题（仓库路径）、清理后的描述摘要（最多 200 字符）、作者（仓库路径第一段及主页）、链接、星标数，链接统一为 `https://cnb.cool/{path}` 并复用仓库主页解析流程；Issue/Pull Request 候选提供标题、摘要（清理高亮 HTML，最多 200 字符）、作者及头像、链接、创建和更新时间、评论数，链接统一为 `https://cnb.cool/{repo}/-/{issues|pulls}/{number}` 并复用现有 Issue/Pull Request 解析流程。

详情请求 `GET /{repo}/-/{issues|pulls}/{number}` 必须携带 `Accept: application/vnd.cnb.web+json`，返回标题、正文、作者、状态、时间和评论计数。配置了登录 Cookie 时会先读取同一网页的 HTML（`Accept: text/html,application/xhtml+xml`），从 `__NEXT_DATA__` 的 `slugVisibility` 确认可见性后再请求详情接口。配置 Cookie 时必须确认仓库可见性，HTML 读取失败或缺少 `slugVisibility` 会直接拒绝解析（fail-closed），无法确认可见性时不返回内容。`slugVisibility` 为 `Secret`（密钥仓库）时直接抛出 `ContentUnavailableError`（`密钥仓库不允许解析`）强制拒绝解析，`slugVisibility` 为 `Private`/`Internal`（私有仓库）时直接抛出 `ContentUnavailableError`（`私有仓库不允许解析`），配置 Cookie 时这些拒绝均发生在请求详情接口之前，不创建 Post、不加载评论；无 Cookie 时匿名 API 若成功只可能是公开仓库，页面可见性无法确认时按公开处理。仅公开仓库允许解析，不提供私有仓库登录后解析、水印或二次确认等跨层行为。正文与评论中的 Markdown 渲染后按顺序提取文字和图片，保留正文中的链接并下载图片，允许的媒体域名为 `cnb.cool` 和 `cnb.cdn-go.cn`。作者信息优先读取 `author_user_context`/`author_meta`（详情接口为 `author_context`）：上下文包含非空 `npc.name` 时视为 NPC 作者，显示名称追加 ` NPC` 标识，不再使用 `author` 字段里底层账号的昵称和头像；`npc.work_mode` 单独出现不代表 NPC。CodeBuddy NPC 的显示昵称从网页 `__NEXT_DATA__` 的 `codeAssistantShowInfo.nickname` 读取（读取失败回退 `npc.name`），头像为 `/ai/{channel}/avatar`；OCI NPC 头像由 `npc.slug`、`npc.sha` 和 `npc.avatar` 拼成 `/{slug}/-/git/raw/{sha}/{avatar}?max_in_byte=10485760`。Issue 评论总数为 `comment_count`；Pull Request 同时统计普通评论、审查结论和行内审查评论，总数为 `comment_count + review_count + review_comment_count`，已合并的 Pull Request 使用 `is_merged` 标记为 `merged`。可见性白名单仅允许 `public`，`private`/`internal`/`secret` 和其余未知值均拒绝解析。

评论、审查和行内评论均来自活动时间线接口 `GET /{repo}/-/{issues|pulls}/{number}/activities?page={page}&page_size=100`，按源顺序过滤掉状态变更等非评论事件。审查结论显示审查状态（如 `approved`、`changes_requested`），行内评论显示 `文件路径:行号`，已删除的行内评论会跳过。评论分页使用 `活动页码:偏移` 游标继续读取下一批，活动页不足 100 条即视为末页。首批评论接口失败时保留 Issue 或 Pull Request 正文，并标记评论区可重试。

扫码登录先以 `Accept: application/json` 请求 `GET /login/state`，读取返回的 `state` 和 `uuid`；该响应同时下发 `__Host-cnb_login_bind` 绑定 Cookie（默认 `Max-Age=600`），后续轮询必须携带。二维码内容由客户端本地生成，固定为 `https://cnb.cool/login/wx/jump?ticket={state}`。轮询请求 `GET /login/state/{state}?uuid={uuid}`，返回 `nickName` 或 `avatar` 时显示已扫码，`confirmed` 为真时保存响应下发的新会话 Cookie，`isExpired` 为真或 HTTP 400 且 `errcode=3`（`state is invalid`）时结束为已过期；轮询遇到临时网络错误或 HTTP 5xx 时返回等待状态继续轮询，永久性协议错误直接失败。登录态通过 `GET /user` 校验并读取 `username`、`nickname`。

`GET /login/state` 和 `/user` 必须发送精确的 `Accept: application/json`；附带 `text/plain` 或 `*/*` 会被 CNB 返回 HTML 登录页。登录成功后保存 Cookie 请求头，并保留 `csrftoken` 供后续需要 CSRF 校验的网页接口使用。扫码就绪和已扫码事件由 CNB 登录流程附带平台专属提示“请使用手机微信 App 扫码验证”和“已扫码，请在手机微信 App 中确认”，前端按现有 `message` 字段展示，无需修改共享前端或 i18n。

实现见 [cnb/](core/parsers/cnb/)。测试见 [仓库、Issue 与 Pull Request 解析](tests/parsers/cnb/test_parser.py)、[搜索](tests/parsers/cnb/test_search.py) 和 [扫码登录](tests/parsers/cnb/test_login.py)。

## Steam

商店游戏搜索、商店页、截图、预告片和玩家评测。商店页按接口顺序保留所有有效截图和预告片，媒体按需下载。评论接口返回的推荐数和不推荐数连同评测查询范围一起保存在平台专有统计中。玩家评测的 `schinese` 和 `tchinese` 分别转换为 `zh-Hans` 和 `zh-Hant`，供翻译判断使用。评论接口受限时仍保留可访问的商店信息。

实现见 [steam.py](core/parsers/steam.py)。测试见 [解析与搜索](tests/parsers/test_steam.py)。

## Wallpaper

支持 Wallpaper（Steam 创意工坊 AppID `431960`）公开链接解析、关键词搜索、评论区与可选的壁纸本体下载。默认走插件配置的代理，过滤限制级（Mature/Adult）内容。

- **免登录搜索与预览**：使用 `Wallpaper搜索 <关键词>` 或在 WebUI 选择 Wallpaper，默认免 API Key 读取创意工坊公开搜索页（按相关性排序），卡片优先展示文件体积、类型与分辨率；填写 `steam_api_key` 后优先调用官方 `IPublishedFileService/QueryFiles/v1/`。详情通过免 Key 的 `ISteamRemoteStorage/GetPublishedFileDetails/v1/` 获取元数据，再读取公开工坊页补全作者、头像、完整简介和评论。
- **评论与翻页**：遵循全局「评论请求数量」，解析阶段保留页面内嵌的全部公开评论；页面未嵌评论或需查看更多页时，通过公开的 `/comment/PublishedFile_Public/render/` 接口读取并在 WebUI 支持续页加载。
- **本体下载（默认关闭）**：需在「解析器 → Wallpaper」中显式开启「下载壁纸本体」（`download_source`），并使用已购买 Wallpaper Engine 的 Steam 账号在「平台管理」或聊天发送 `扫码登录 wallpaper` 完成登录（也可在 Cookies 中填入 `{"account_name":"...","refresh_token":"..."}`）。扫码登录全流程仅发送 1 张二维码，轮询时静默跟进 Steam 轮换的 `client_id` 避免聊天刷屏；未扫码 60 秒后过期，已扫码后保留至少 30 秒确认时间，服务端返回过期或拒绝等终止状态会提前结束，临时性 `EResult` 会在轮询窗口内有限次重试。视频壁纸通过 `MediaSource` 按需延迟下载；Scene 场景壁纸开启 `unpack_scene` 后会自动解包 `.pkg`/`.tex` 提取主背景图与音频，下载目录按版本缓存并自动 LRU 淘汰，超限（`network.source_max_size`）时自动跳过本体仅展示预览。
- **可选依赖**：仅使用免登录搜索、预览和评论时无需额外依赖。使用扫码登录需安装 `qrcode`；开启本体下载需安装 `cryptography`（以及处理 Zstd 分片时的 `zstandard`）；解包 LZ4 压缩的 `.tex` 纹理需安装 `lz4`。未安装时会自动降级并提示缺失项。

实现见 [wallpaper/](core/parsers/wallpaper/)。测试见 [tests/parsers/wallpaper/](tests/parsers/wallpaper/)。

## Telegram

公开频道和群组可以直接发[帖子链接](https://t.me/telegram/459)。也支持 `t.me/s/频道/消息号` 和带话题编号的链接。网页预览里能看到的图片和视频通常无需登录。网页只给了封面时，登录后可以尝试获取原视频。

相册默认一起发，图和视频保留原来的顺序。如果只想看分享的那一条，在 Telegram 配置里打开「按 ?single 只取相册中的一条」，再发带 `?single` 的链接。普通链接仍会解析整个相册。

需要登录时，先在 AstrBot 的 Python 环境安装 `Telethon`（1.x），再到 [my.telegram.org](https://my.telegram.org) 申请 API ID 和 API Hash，填进「解析器」下的 Telegram 配置。保存后由管理员私聊机器人发送 `扫码登录 Telegram`。开启了两步验证的账号可直接填写有效的 StringSession。不要把它发到聊天里。

使用 SOCKS 代理时，网页预览和媒体下载需要安装 `aiohttp-socks`。Telethon 支持 HTTP 和 SOCKS 代理，不支持 `https://` 代理地址。

**升级后，私密链接默认关闭。** 要解析 `t.me/c/群组编号/消息号` 或 `t.me/c/群组编号/话题编号/消息号`，需打开「允许解析私密群组和频道」，保存并确认插件重载成功。

机器人用同一个 Telegram 账号取消息。开启后，群友即使没加入目标频道，也可能通过机器人看到该账号能读取的消息。自动解析的会话白名单只管自动解析，工具和 WebUI 也能解析私密链接。请只在可信环境开启。

私密帖和公开帖一样会缓存 15 分钟。同一账号下，重复解析相同链接可能拿到之前的内容。更换登录凭据或重载插件会清除旧的解析缓存。

实现见 [telegram](core/parsers/telegram/)。测试见 [解析和下载](tests/parsers/test_telegram.py)、[访问控制](tests/parsers/test_telegram_access.py)。

## QQ空间

公开说说正文、图片、视频和评论。图片与视频按来源顺序展示，外部链接随原正文保留。分享页、API 和媒体处理分模块实现。启用评论采集时，登录后的说说详情会补充分享页预览中的一级评论和楼中楼。配置中的 Cookie 更新后会清理平台缓存，OneBot 自动登录态在重新解析时读取。评论总数优先使用详情响应给出的总数，其次使用分享页的总数。评论和楼中楼中的站内表情从腾讯 CDN 免登录加载，图片不可用时保留原标记。

浏览量取自公开分享页。具备登录态时，从说说详情读取平台展示的发布设备或客户端，并显示在浏览量右侧。评论保留来源提供的 ID、置顶状态和发布设备或客户端。楼中楼保留已知的回复对象昵称，正文中的用户提及显示为「@昵称」。

搜索候选和说说详情优先使用来源提供的作者头像，缺失时按作者 QQ 号获取 QQ 头像。

使用 `QQ空间搜索 <QQ号>` 或在插件 WebUI 选择 QQ 空间，可以按 QQ 号查看说说。搜索使用输入中的第一段连续数字，例如 `QQ空间搜索 QQ号 123456789`。通过 OneBot 登录态或手填 QQ 空间 Cookie 请求说说列表，按接口顺序分页展示当前账号可见的说说。点选后通过说说详情接口请求完整正文、媒体和已配置采集的评论。

实现见 [qzone/](core/parsers/qzone/)。测试见 [解析](tests/parsers/qzone/test_parser.py)、[API](tests/parsers/qzone/test_api.py)。

## 微步云沙箱

支持解析 `s.threatbook.com/report/file/<文件哈希>` 公开样本报告，哈希支持 MD5、SHA1 和 SHA256。免登录读取判定与样本概览、文件哈希、引擎检出结果、静态分析（压缩包内文件）、动态行为特征、进程列表、释放文件、内存文件与运行截图。仅调用 `s.threatbook.com` 的匿名公开接口，不保存 Cookie，不提供登录流程；报告不存在、接口提示无报告或请求异常时提示不可用，可选接口失败时保留已有概览。默认启用。

实现见 [threatbook.py](core/parsers/threatbook.py)。测试见 [解析](tests/parsers/test_threatbook.py)。
