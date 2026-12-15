# WaytoAGI 每日知识库更新 RSS

把 WaytoAGI 官网 `/picks`（飞书文档「WaytoAGI每日知识库更新」的官网镜像）转成标准 RSS 2.0，供 Inoreader 等阅读器订阅。只含每日知识库更新，不含活动赛事或公众号推文。

## 订阅地址

启用 GitHub Pages 后：

```
WaytoAGI 每日知识库更新：
https://h3ddt42.github.io/waytoagi-rss/waytoagi-picks.xml

中国青年报 · 每日电子版（全部版面，含正文）：
https://h3ddt42.github.io/waytoagi-rss/zqb-daily.xml
```

把地址粘进阅读器的「添加订阅」即可。

## 中国青年报 RSS（zqb_daily_rss.py）

- 数据来源：`https://zqb.cyol.com/pc/layout/YYYYMM/DD/node_NN.html`（版面页，01 版里能拿到全部版面）与 `https://zqb.cyol.com/pc/content/YYYYMM/DD/content_<id>.html`（文章页）。
- 抓取最近 3 天（`--days 3`）的全部版面文章：标题、作者、版面（category）、正文 HTML 与图片。
- 与 WaytoAGI 一样，自动任务每天 08:30（北京时间）重建，正文直接写入 `description`，完整不截断。

## 工作原理

- `waytoagi_picks_rss.py` 抓取 `https://www.waytoagi.com/picks` 的每日页，解析 `li.pick-card`。
- 站内 `/kb/` 文章会把全文塞进 `content:encoded`（不含正文的条目只给封面、摘要和飞书链接）。
- `.github/workflows/rss.yml` 每天 08:30（北京时间）自动跑一次，把生成的 `waytoagi-picks.xml` 提交回仓库。
- GitHub Pages 直接托管仓库根目录的 xml，于是有了一个永久公网 URL。

## 启用 Pages

仓库 → Settings → Pages → Build and deployment：

- Source: **Deploy from a branch**
- Branch: `main` / `/ (root)`
- 保存后等待几十秒，访问上面的订阅地址确认能打开。

## 本地运行

```bash
python waytoagi_picks_rss.py
python waytoagi_picks_rss.py --days 7
python waytoagi_picks_rss.py --refresh     # 清缓存重抓
```

依赖：Python 3.9+，只用标准库。

## 注意事项

- 官网只镜像了约 1/3 文章的全文，其余条目在 feed 里是标题 + 封面 + 飞书链接。
- 索引页每次都重新抓（`max_age=0`），否则发现不了新日期；单日页缓存 12 小时，正文缓存 7 天。
