# DramaWave 短剧投放文案接口对接说明（FB / TT）

每条广告只需提供剧库的 content_id。服务端自动识别剧目和语种，随机返回一对标题和正文。FB 和 TT 共用一个内网接口，无需提供剧名、剧情或语言，也无需回传广告创建结果。

## 开发接入

选定剧目和平台后，在写入投放队列前调用。仅替换系统默认文案，保留投手手填内容和已发布广告。

```
POST http://10.89.0.125:8944/api/integrations/v2/drama-ad-copies
Authorization: Bearer <现有 Page 画像接口令牌>
Content-Type: application/json
```

- 从现有 Page 画像接口允许的内网发布机调用。凭据沿用服务端配置，不要写入前端、文档或日志。
- 每批只传一个平台，支持 1 至 100 项，UTF-8 JSON 请求体上限为 64 KiB。超限时拆批。
- 建议整批取稿最多等 2 秒，连接、读取和分批合并计时。超时保留原默认文案继续建队，确保 5 秒内有文案可用。建队过程中不等待补稿，不循环重试。

### 可直接联调的请求

在有权限的发布机上执行以下 Bash 示例。FB_PAGE_ASSIGNMENT_API_TOKEN 代表已有的服务端凭据。将 fb 换成 tt 即可请求 TikTok 文案。

```
curl --silent --show-error --connect-timeout 1 --max-time 2 \
  -X POST 'http://10.89.0.125:8944/api/integrations/v2/drama-ad-copies' \
  -H "Authorization: Bearer ${FB_PAGE_ASSIGNMENT_API_TOKEN}" \
  -H 'Content-Type: application/json' \
  --data-raw '{"product_id":1479,"platform":"fb","items":[{"content_id":"psCnOAumkq"},{"content_id":"Tw97gM0uVz"}]}'
```

### 请求字段

- product_id 必填，整数。首版固定为 1479。关联落地页也传所属 DramaWave 剧库产品编号。
- platform 必填，字符串。Facebook 传 fb，TikTok 传 tt，均用小写。
- items 必填，数组。每项代表一次独立抽取。同剧要取 3 对就传 3 个相同项，允许重复抽中同一对。
- items[].content_id 必填，字符串。使用剧库中唯一的剧 ID，区分大小写。最长 128 个可打印 ASCII 字符且不含空格。不要传资源 ID、series_code 或数据库行号。
- external_task_id 可选，1 至 128 个可打印字符。用于关联批次，传入时原样返回。重复调用会重新抽取。

## 请求与响应示例

一次为两条广告取稿。接口按原顺序逐项返回，保留重复项。以下示例展示字段格式，实际标题和正文会随抽取变化。

```
{
  "product_id": 1479,
  "platform": "fb",
  "items": [
    {
      "content_id": "psCnOAumkq"
    },
    {
      "content_id": "Tw97gM0uVz"
    }
  ]
}
```

```
{
  "results": [
    {
      "content_id": "psCnOAumkq",
      "title": "A Mother’s Fight",
      "body": "Sophia seeks revenge on Vincent after he betrayed her.",
      "source": "ai",
      "copy_source": "ai",
      "copy_id": "1479-psCnOAumkq-en-fb-42"
    },
    {
      "content_id": "Tw97gM0uVz",
      "title": "Contract Bride",
      "body": "Adam suspects Nina wants money; can she prove otherwise?",
      "source": "ai",
      "copy_source": "manual",
      "copy_id": "1479-Tw97gM0uVz-en-fb-63"
    }
  ]
}
```

### 如何选用返回值

先按位置核对 content_id，再按 source 处理。将同一项的 title 和 body 配套保存，队列重试优先复用已保存文案。缺项、错位或文案为空时，仅该项保留原配置。

- ai 表示命中成稿库。可原样保存 copy_id 用于排查，无需解析。
- template 表示正在备稿。服务端已知剧名且支持对应语种时返回剧名模板，可直接使用。
- default 表示保留原默认文案。首次遇到未知剧 ID 时，后台会异步查剧并尝试补稿。缺稿或单项输入无效不影响同批其他项。

命中成稿库时，`copy_source` 表示库中记录的文案来源。旧稿缺少来源时默认返回 `ai`。同一批中的文案来源可以不同。模板和默认文案均不返回 `copy_source` 或 `copy_id`。调用方可按需记录来源，原请求参数和按 `source` 选稿的逻辑保持不变。

以下是生成中和暂无资料时的返回项示例。

```
{
  "results": [
    {
      "content_id": "psCnOAumkq",
      "title": "The Godmother's Vengeance",
      "body": "Watch on DramaWave",
      "source": "template",
      "reason": "copy_pending"
    },
    {
      "content_id": "examplePending",
      "title": "DramaWave",
      "body": "DramaWave",
      "source": "default",
      "reason": "no_ready_copy"
    }
  ]
}
```

### 异常处理

- HTTP 200 时逐项读取 source。单项输入无效时 reason 为 invalid_item。
- HTTP 400 检查 JSON、产品、平台、批量条数和追踪标识。401 检查 Bearer 凭据，403 核对调用机器权限。
- HTTP 404 或 405 检查路径和 POST 方法。413 请缩小请求体。503、网络中断、解析失败或超时时，未取到文案的项保留原默认文案。
- 排查时保留响应头 X-Request-ID、请求时间、批次、content_id、平台、状态码和实际采用的来源。请勿记录或发送凭据。

## 备稿规则与联调

每部剧首批 FB 和 TT 各备 100 对。标题与正文只在同剧、同语种、同平台的同一剧情冲突内搭配，单独的标题或正文可重复。按完整文案对随机抽取，使用次数不限。旧稿按剧、按平台逐步替换，换稿期间旧库存继续服务已接入的调用方。

评估投放效果时，建议发布端将实际采用的 copy_id、最终标题和正文与广告 ID、平台、content_id、素材 ID 一起保存。copy_id 按不透明字符串处理，不解析末尾的数字。动态创意只有广告级回报时，按实验组统计，避免把一条广告的全部成绩同时算给多条文案。无需增加接口调用。

后台每小时检查剧目广告消耗。FB、TT 合计每满 1,000 美元，两端各新增 10 对。含首批在内，单剧两端合计最多 1,000 对，达到上限后继续随机使用。

请在实际建队机器上分别测试 fb 和 tt，核对鉴权、返回顺序、剧目匹配、最终广告字段和超时回退。取稿接口只返回文案，联调本身不会创建广告。
