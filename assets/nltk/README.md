# assets/nltk — 随包分发的 NLTK 数据（离线兜底）

`averaged_perceptron_tagger_eng.zip` 是 NLTK 的英文词性标注器资源包，
**不是本项目的代码**：GPT-SoVITS 的 `text/english.py` 调 `nltk.pos_tag`，
NLTK ≥ 3.9 需要这份资源才能处理混语台词里的 `<en>…</en>` 片段。

## 为什么随仓库放一份

安装包与引擎仓都不带这份数据。缺失时，只要台词里有一句英文混读就会
`LookupError: taggers/averaged_perceptron_tagger_eng not found`。
`backend/infra/nltk_data.py::ensure()` 的就位顺序是：

1. 数据根里已存在（`<数据根>/nltk_data/taggers/averaged_perceptron_tagger_eng`）→ 直接用；
2. **安装包内置副本（本文件）** → 解压到数据根，空白离线机也能用；
3. 网络下载兜底（jsdelivr → raw.githubusercontent）。

所以这份 zip 只在「本地没有、且没网」时才会被用到，属于纯兜底资产。

## 来源与许可

- 上游：<https://github.com/nltk/nltk_data>（`packages/taggers/averaged_perceptron_tagger_eng.zip`）
- 许可以上游仓库声明为准（NLTK 数据包为 Apache License 2.0 系列）。
  本仓库的 AGPL-3.0 不改变该资源的许可；再分发时请保留上游版权与许可信息。
- 更新方式：从上游重新下载同名 zip 覆盖本文件即可，代码按文件名定位，无需改配置。
