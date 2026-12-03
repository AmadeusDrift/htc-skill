# Simplified configuration and output schema

## Operator-facing form

One `填写配置` worksheet with four editable values:

| Field | Meaning / default |
|---|---|
| SKU格式 | Full prefix and a padded numeric example, e.g. `HUNI-FLPH2030-JIT-00001` |
| 当前最后SKU序号 | Last already used, e.g. text `00820`; next is `00821` |
| 标题模板 | English fixed text with `{关键词}`; retain product-specific dimensions |
| 标题最大字符数 | Default 100; retain current product-specific limit when supplied |

No operator, store, product, independent artwork-ID, padding toggle, language, or test-quantity input is needed. Show defaults as brief noneditable explanatory text: artwork ID=SKU; zero padding on; word spaces kept; filename stem≤15 including spaces; English; preserve format; no image edits; all eligible artwork; avoid brand/character names.

For an old workbook, use SKU format and last SKU sequence only for numbering. Any old artwork counter or “不补零” setting must not strip a padded SKU sample. Keep nonconflicting title and filename limits. Record any old quantity discrepancy without limiting the run.

## Numbering

`HUNI-FLPH2030-JIT-00001` + last `00820` → first `HUNI-FLPH2030-JIT-00821`.

`HUVT.MP-18Y-JIT-001` + last `058` → first `HUVT.MP-18Y-JIT-059`.

`PREFIX-99999` at five-digit width → next `PREFIX-100000`, never truncate.

Store IDs and SKUs as text. Artwork ID must equal the entire SKU, including all leading zeros.

## Outputs

`01_图案映射表.xlsx`, `02_关键词命名图片/`, `03_SKU命名图片/`, plus a complete ZIP.

Minimum mapping fields: 图案ID, 原文件名, 关键词文件名, 命名关键词, 完整图案关键词, 标题, 标题字符数, SKU, SKU文件名, 关键词图片路径, SKU图片路径, 审核状态. Optional audit columns: filename stem length, source SHA-256, width, height, available legacy metadata.

Image copies preserve source bytes. Filename stems retain word spaces and are unique, within the configured limit counting spaces. Source filename sorting must be deterministic and documented in the summary.
