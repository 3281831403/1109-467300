# wiki_archive：实验组旧 Wiki 本地存档

从旧 Wiki 搬来的页面、模板历史版与发布记录，供 `src/wikireplay/` 展开引擎复刻当年正文。

## 布局

- `pages/`：入口页（甲报告、乙报告）的 wikitext。
- `templates/<模板名>/v<N>.wiki`：模板历史版，版号即目录里的文件名。
- `renames.json`：本批模板改名表（旧名 → 现名），展开时按此解析。
- `publications.json`：发布记录。`pins` 为各次发布钉住的模板版号；`signed: true` 的签章原件不得重跑或改版，沿旧出处回查。

## 复刻范围

只读普通模板、参数默认值、onlyinclude/noinclude/includeonly 与上列改名。
原作者写了空参数就按空；实在没传才走默认值。
在本页直读与被别人当模板引用，可见部分各守各的约定。

## 重新生成交班报告

```
.venv/bin/python -m wikireplay.handover
```

输出到仓库根目录的 `HANDOVER.md`。
