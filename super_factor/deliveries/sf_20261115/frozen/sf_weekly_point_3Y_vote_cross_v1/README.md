# 3Y × weekly_point · sf_weekly_point_3Y_vote_cross_v1

用 Python 3.11 安装 `requirements.txt`，然后执行：

```sh
python run_frozen.py --data-dir DIR --out FILE
shasum -a 256 -c SHA256SUMS
```

数据目录与研究快照同结构，需保留至少一个滚动窗口的历史。
+1 表示收益率上行。特征日期晚于 2026-08-18 的独立样本外评估由用户运行。
最后的待兑现预测只在有对应目标标签后进入评分。
