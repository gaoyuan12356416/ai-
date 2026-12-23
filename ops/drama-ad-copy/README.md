# DramaWave 短剧投放文案接口对接说明（FB / TT）

首版已在香港内网上线，适用产品为 DramaWave（1479）。FB 和 TT 共用一个接口。建队时为每条广告随机取一对标题和正文，取稿不会创建广告。无需回传广告创建结果。

## 开发接入

在选定剧目、语言和平台之后，写入投放队列之前调用。只替换系统默认文案，保留投手手填内容。

```
POST http://10.89.0.125:8944/api/integrations/v2/drama-ad-copies
Authorization: Bearer <现有 Page 画像接口令牌>
Content-Type: application/json
```
- 从现有 Page 画像接口允许的发布机内网调用，沿用其服务端鉴权配置。令牌不要写入前端、文档或日志。
- 同一批次只传一个平台。每次 1 至 100 项，请求体最多 64 KiB，使用 UTF-8 JSON。超过上限请拆批。
- 建议整批取稿最多等 2 秒，连接、读取和分批合并计时。超过期限就用原默认文案继续，确保 5 秒内有文案可用。建队过程中不等待补稿，不循环重试。

### 可直接联调的请求

以下 Bash 示例在有访问权限的发布机上执行。FB_PAGE_ASSIGNMENT_API_TOKEN 代表发布端已有的凭据配置。把 fb 换成 tt 即可试选 TikTok 文案。

```
curl --silent --show-error --connect-timeout 1 --max-time 2 \
  -X POST 'http://10.89.0.125:8944/api/integrations/v2/drama-ad-copies' \
  -H "Authorization: Bearer ${FB_PAGE_ASSIGNMENT_API_TOKEN}" \
  -H 'Content-Type: application/json' \
  --data-raw '{"product_id":1479,"platform":"fb","items":[{"drama_id":"psCnOAumkq","language":"en"},{"drama_id":"Tw97gM0uVz","language":"en"}]}'
```

### 请求字段
- product_id 必填，整数。首版固定为 1479。即使是关联落地页，也传所属 DramaWave 剧库产品编号。其他产品维持原流程。
- platform 必填，字符串。Facebook 传 fb，TikTok 传 tt，均用小写。
- items 必填，数组。每个位置代表一次独立选稿。同剧要取 3 对就传 3 个相同项。允许重复抽中同一对。
- items[].drama_id 必填，字符串。使用剧库 content_id，保留大小写，最长 128 个 ASCII 字符且不含空格。不能传资源 ID、series_code 或数据库行号。
- items[].language 必填，字符串。使用目标投放版本的剧库语言码，如 en、es、pl、zh-tw。返回时转小写，下划线转为短横线。
- items[].drama_name 可选，字符串。已确认匹配该剧和目标语言时才传，最长 200 字符。仅供本地尚无剧名时套用模板。
- external_task_id 可选，1 至 128 个可打印字符。用于关联业务批次，传入则原样返回。重复调用会重新抽取。

## 真实请求和响应

这一批是两部英语短剧。响应与输入逐项同序，重复位置也保留。每次调用的标题和正文可能不同。

```
{
  "product_id": 1479,
  "platform": "fb",
  "items": [
    {
      "drama_id": "psCnOAumkq",
      "language": "en"
    },
    {
      "drama_id": "Tw97gM0uVz",
      "language": "en"
    }
  ]
}
```

```
{
  "results": [
    {
      "drama_id": "psCnOAumkq",
      "language": "en",
      "title": "A Mother’s Fight",
      "body": "Sophia seeks revenge on Vincent after he betrayed her.",
      "source": "ai",
      "copy_id": "1479-psCnOAumkq-en-fb-42"
    },
    {
      "drama_id": "Tw97gM0uVz",
      "language": "en",
      "title": "Contract Bride",
      "body": "Adam suspects Nina wants money; can she prove otherwise?",
      "source": "ai",
      "copy_id": "1479-Tw97gM0uVz-en-fb-63"
    }
  ]
}
```

### 如何选用返回值
- 先按位置核对 drama_id 和 language。只把同一项中的 title 和 body 成对保存。缺项、错位或文案为空时，该项沿用原配置。队列重试优先使用已保存的文案。
- source 为 ai 时，使用返回的剧目文案。copy_id 是这对文案的标识，可随队列保存用于排查。
- source 为 template 时，是同语言剧名模板，可直接使用。后续队列有机会取到新生成的文案。
- source 为 default 时，保留原有默认文案。reason 可能为 invalid_item 或 no_ready_copy。缺稿不会中止同批其他项。

下面是其中一部剧首次缺稿时的真实返回项。后台补齐后，相同请求已可取到上面的 AI 稿。

```
{
  "drama_id": "psCnOAumkq",
  "language": "en",
  "title": "The Godmother's Vengeance",
  "body": "Watch on DramaWave",
  "source": "template",
  "reason": "copy_pending"
}
```

### 异常处理
- HTTP 200 表示接口正常返回。逐项读取 source。批次中个别剧目资料缺失或输入字段不合法时，其余项继续返回。
- HTTP 400 检查 JSON、产品、平台、批量条数和追踪标识。401 检查 Bearer 凭据，403 核对调用机器是否属于现有发布机清单。
- HTTP 404 或 405 检查路径和 POST 方法。413 请缩小请求体。503、网络中断、无法解析或超时，本批未取得结果的项保留默认文案。
- 排查时保留响应头 X-Request-ID、请求时间、业务批次、剧 ID、平台、语言、状态码和实际采用的来源。无需发送或记录鉴权信息。

## 备稿规则与验收

每部剧首批 FB 和 TT 各 100 对。每对由同剧同语言、同平台的标题和正文搭配而成，标题或正文可以重复，使用次数不限。只影响新建广告。

后台每小时检查剧目广告消耗。FB、TT 合计每满 1,000 美元，两端各新增 10 对。含首批在内，单剧两端合计最多 1,000 对。达到上限后继续随机使用。取稿请求不等待模型或报表。

2026 年 12 月 23 日香港服务机通过自身内网地址实测。6 并发，单项与 100 项各 50 次，共 5,050 项，全部返回 200。单项最慢 16.57 毫秒，100 项最慢 18.22 毫秒。批量样本重复使用两部真实剧。

接入时请在实际建队机器上各测一次 fb 和 tt，核对凭据、剧目语言、最终映射字段和超时回退。以上耗时不包含发布机跨机网络及平台广告创建。
