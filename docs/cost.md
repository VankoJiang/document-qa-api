# Cost breakdown

English | [简体中文](cost.zh-CN.md)

Calculated on 2026-12-27 from the [Volcengine Ark price page](https://docs.volcengine.com/docs/ark/model-pricing?lang=zh); check there for current prices. All amounts are in Chinese yuan (¥). They cover model fees only, without servers, bandwidth, storage or retries, and do not count any cache discount.

## Prices (¥ per million tokens)

| Model | Condition | Input | Audio input | Output |
|---|---|---|---|---|
| Doubao 2.0 Mini (default) | Input up to 32K | 0.20 | 3.00 | 2.00 |
| | 32K–128K | 0.40 | 6.00 | 4.00 |
| | 128K–256K | 0.80 | 12.00 | 8.00 |
| DeepSeek V4.1 Flash (fallback) | Peak hours | 2.00 | – | 8.00 |
| | Off-peak hours | 1.00 | – | 4.00 |

Chinese text measured about 0.73 tokens per character, so the price steps are at about 44,000 and 175,000 characters.

## Processing files

| File | Cost |
|---|---|
| Word, web pages, PDFs with text, and similar | ¥0 |
| Scanned pages and images | About ¥0.0014 per page, or ¥0.0023 for a dense page |
| Recordings | About ¥0.09 per hour |

If the same tenant uploads the same file again while it is kept, it is not recognised again.

## Each question

| Length of the material (Chinese characters) | Doubao 2.0 Mini | DeepSeek (peak) |
|---|---|---|
| A few hundred | ¥0.0003 | ¥0.0016 |
| Web page of 16,000 | ¥0.002 | ¥0.013 |
| 30,000 | ¥0.005 | ¥0.042 |
| 100,000 | ¥0.03 | ¥0.125 |
| 200,000 or more | ¥0.12 | ¥0.25 |

A question answered by looking at a scanned page directly costs about ¥0.0006.

## Estimating the total

This mix is an assumption, so replace it with your own data: 25% each of short documents, web pages and 30,000-character documents, 10% of 100,000 characters, and 5% each of documents over 200,000 characters, 5-page scans and 30-minute recordings, with 3 questions per file. The average is about ¥0.035 per file, and about half of it comes from the documents over 200,000 characters.

| Files per day | Cost per month (30 days) |
|---|---|
| 10,000 | About ¥11,000 |
| 100,000 | About ¥106,000 |
| 1,000,000 | About ¥1,060,000 |

## Spending less

- **Lower the limit on source text.** `DOCQA_CONTEXT_CHARS=160000` avoids the most expensive step. A question about a very long document drops from about ¥0.12 to ¥0.05, and the total above by about 30%. The model then sees 40,000 fewer characters at a time; the effect on accuracy has not been tested.
- **Watch the fallback model.** If it answered every question, the average above would be about ¥0.12, or 3.5 times the default.

## Where the numbers come from

- **Measured usage:** short documents, web pages, 30,000-character documents, scanned pages viewed directly, and the input of recordings.
- **Estimated:** questions about 100,000 characters or more, most of the fallback figures, and the output of scan recognition and transcription.
- Cached input is cheaper, but no cache hit has been seen in testing.
- The API's `usage` covers only questions, not scan recognition or transcription.
