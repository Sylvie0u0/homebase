# Memory recall evaluation

40 memories, 51 messages (43 with a relevant memory, 8 with none). English, Chinese and cross-language pairs.

## Ranking (is the right memory near the top?)

| embedder | hit@1 | hit@3 | recall@3 | recall@6 | precision@3 | MRR |
|---|---|---|---|---|---|---|
| hashing-v1 | 35% | 53% | 50% | 57% | 18% | 0.48 |
| sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 | 77% | 93% | 93% | 96% | 33% | 0.86 |

## As deployed (top 6, above the threshold — what the model actually sees)

| embedder | threshold | precision | recall | F1 | false alarms | avg recalled | best threshold (F1) |
|---|---|---|---|---|---|---|---|
| hashing-v1 | 0.15 | 54% | 28% | 0.37 | 0% | 0.5 | 0.125 → P 45%, R 39%, F1 0.42 |
| sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 | 0.45 | 72% | 63% | 0.67 | 0% | 0.8 | 0.43 → P 70%, R 72%, F1 0.71 |

## Speed

- hashing-v1: 0.2 ms per message (median), 0.2 ms p90
- sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2: 2.1 ms per message (median), 2.5 ms p90

## Misses for hashing-v1 (relevant memory not in the top 3)

- Can you recommend something to order at the coffee shop?
- 晚饭做什么好
- Any easy recipes I could cook tonight?
- 微积分作业好难
- My roommate is moving out, what should I do?
- 周日晚上有什么安排
- Should I start applying for internships now?
- 明天考试了好紧张
- Recommend some music for studying
- 周一早上想加一节课，可以吗
- How long does it take me to walk to the library?
- 下学期要不要选早上的课
- Help me with my linked list assignment
- 明天降温到零下
- Why am I always so tired in the morning?
- 推荐几本书给我
- I want to pick up an instrument again
- Remind me to stay hydrated
- 我是不是该去洗牙了
- It's pouring outside today

## Misses for sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 (relevant memory not in the top 3)

- Can I make it to a 7pm movie on Thursday?
- What should I do this Saturday afternoon?
- Our club needs to plan its budget for spring
