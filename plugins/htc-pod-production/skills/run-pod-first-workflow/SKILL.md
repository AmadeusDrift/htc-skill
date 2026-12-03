---
name: run-pod-first-workflow
description: Process a POD artwork folder or ZIP using a simple SKU configuration, inspect artwork for English keywords, generate zero-padded SKUs and identical artwork IDs, export a mapping XLSX, and produce keyword-named and SKU-named image folders plus a complete ZIP.
---

# POD First Workflow

Read [references/config-and-output-schema.md](references/config-and-output-schema.md) before processing. Offer [assets/POD第一工作流_运营配置表.xlsx](assets/POD第一工作流_运营配置表.xlsx) for a blank configuration.

## Inputs and defaults

Require a source artwork folder or ZIP and a usable SKU format plus the last-used sequence. The simplified workbook asks only for SKU format, last-used sequence, title template, and title limit. The title fields may retain defaults or come from the user's message.

- Artwork ID equals SKU; do not request a separate artwork-ID format or counter.
- Do not require operator, store, or product fields. Keep the complete SKU prefix as supplied; never guess the meaning of prefix segments. Legacy metadata may be retained in a mapping when available.
- Sequence padding is enabled by default. Infer minimum width from the terminal numeric sample in the SKU format: `PREFIX-00001` means five digits, `PREFIX-001` means three. Use `scripts/sku_rules.py` for deterministic parsing/formatting when practical. If only a prefix is supplied, use at least five digits and any larger width explicitly supplied by the user or last-used sequence. Preserve prefix punctuation and append a hyphen only if a bare prefix lacks a separator.
- **Never remove leading zeros from an explicitly padded SKU example, even if a legacy workbook says “不补零”.** The user's correction establishes padding as the workflow default. Only a newer explicit user request can disable it. Sequence `00820` must remain `00820`; width is a minimum and must not truncate larger sequences.
- English naming keywords and titles; retain single spaces between filename words. Ignore legacy “删除空格” unless the user explicitly requests deletion for the current run.
- Filename stem maximum 15 characters, counting spaces; omit artwork ID; preserve original image format. Other legacy nonconflicting naming limits remain usable.
- Process all eligible artwork. Test quantity is optional information, never a cap; record any discrepancy with an old filled quantity.
- Avoid brand, franchise, celebrity, and copyrighted character names; do not change artwork pixels.

## 图片命名

命名关键词写盘前必须运行同包的 ../htc-listing-workflow/scripts/name_artwork.py。将本批已识图的候选写成 JSON 数组，每行含 source（原图绝对路径）和 keyword；执行 python -B ../htc-listing-workflow/scripts/name_artwork.py --input 候选.json --output 02_关键词命名图片 --report 命名自查.json（脚本路径按本 Skill 所在位置解析）。它先检查整批，命中避用词时读取报告，按真实画面重新起名再运行，通过后由脚本生成图片副本。禁止手工复制绕过检查。Jeep（含吉普、大小写及连写变体）绝对禁用。不得靠改写拼写掩盖真实品牌标识。词库中的 visual_notes 单独用于识图核对。最终关键词同步到映射表及标题。

## Process

1. Read configuration with spreadsheet tooling. Treat the last-used SKU value as used; start at `last + 1`. Never infer counters from source filenames. If last-used SKU is missing, request it; do not guess.
2. Safely extract ZIP if needed; inventory formats, dimensions, hashes, and folder depth. Prefer main/root artwork folders. Exclude explicitly named carousel/mockup folders such as `轮播图` unless the user authorizes inclusion.
3. Inspect every eligible image. Create a short accurate English naming keyword and a fuller comma-separated visual description. Make readable filenames unique within the batch, within the stem limit including spaces. Shorten using meaningful words rather than removing spaces or cutting through a word. Use a spaced number suffix if needed for uniqueness and budget its length.
4. Sort source files deterministically; generate continuous padded SKUs from the independent last-used SKU value. Set artwork ID to exactly the same full string. Replace `{关键词}` or equivalent in the title template with the naming keyword and normalize accidental whitespace at the boundary. Preserve the template and flag over-limit titles instead of truncating them.
5. Copy original bytes to `02_关键词命名图片/<keyword>.<original extension>` and `03_SKU命名图片/<SKU>.<original extension>`; no recompression or pixel edits.
6. Use the spreadsheet skill and Artifact Tool for `01_图案映射表.xlsx`. Include 图案ID, 原文件名, 关键词文件名, 命名关键词, 完整图案关键词, 标题, 标题字符数, SKU, SKU文件名, both relative image paths, and 审核状态. Operator/store/product are optional legacy columns, never required inputs. Add run summary with source/processed counts, padded ID/SKU range, rules, and exceptions. Use formulas for title length/review status where practical and scan formula errors.
7. Verify counts across workbook and both folders, filename uniqueness/length/spaces, continuous SKUs beginning at `last+1`, correct zero width, exact artwork-ID=SKU equality, copied-image hashes against corresponding sources, image decode integrity, and no formula errors. Package the three outputs into one ZIP and expose XLSX separately. Check ZIP integrity too.

## Corrections and handoff

Never overwrite an accepted run; use a new versioned result folder. State count mismatches, title-limit conflicts, and any verification limitation in the final handoff. Keep all prior accepted outputs intact.
