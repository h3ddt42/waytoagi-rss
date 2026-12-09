# WaytoAGI 每日知识库更新 RSS

把 WaytoAGI 官网 `/picks`（飞书文档「WaytoAGI每日知识库更新」的官网镜像）转成标准 RSS 2.0，供 Inoreader 等阅读器订阅。只含每日知识库更新，不含活动赛事或公众号推文。

## 订阅地址

启用 GitHub Pages 后：

```
https://h3ddt42.github.io/waytoagi-rss/waytoagi-picks.xml
```

把这个地址粘进 Inoreader 的「添加订阅」即可。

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
