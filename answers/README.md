# 标准答案库

美赛没有标准答案，但国赛的部分题目有（尤其是确定性计算类子问题）。
`wrong_answer` 变异需要这里的答案键才能工作。

## 文件命名

`{赛事}-{年份}-{题号}.json`，例如 `CUMCM-2025-A.json`。

## 格式

```json
{
  "contest": "CUMCM", "year": 2025, "problem": "A",
  "source": "官方解答 / 评委评论《...》/ 出题人文章",
  "status": "verified | unverified_placeholder",
  "answers": [
    {
      "id": "q1_shield_duration",
      "label": "问题一 有效遮蔽时长",
      "value": 1.381,
      "unit": "s",
      "tolerance_rel": 0.02,
      "match": ["有效遮蔽时长", "遮蔽时长"]
    }
  ]
}
```

- `value` — 标准答案。**必须有出处**，写在 `source` 里。
- `tolerance_rel` — 相对容差。不同队伍的数值积分步长不同，答案会有小幅差异，
  容差之内视为正确。
- `match` — 该答案在论文中出现时附近的关键词，用于定位。

## 纪律

**`status` 不是 `verified` 的键不得用于评测。** 没有出处的"标准答案"比没有
答案更危险：它会把论文的正确结果判成错误，而你无从察觉。
