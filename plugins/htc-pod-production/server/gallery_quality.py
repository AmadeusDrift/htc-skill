"""Verify gallery planning, actual rendered slots, and the Codex review before delivery."""
import unicodedata

from artifacts import artifact, digest, read, reference, require


IMAGE_TYPES = {".jpg", ".jpeg", ".png"}
QUALITY_CHECKS = {"scenes", "composition", "selling_points", "visual_proof", "product_fidelity", "mobile_readable"}
PLAN_FIELDS = {
    "scene": "场景", "composition": "构图", "lighting": "光线", "buyer_question": "买家问题",
    "selling_point": "核心卖点", "planned_evidence": "画面证据", "fact_source": "事实来源",
}
DISTINCT_FIELDS = ("buyer_question", "selling_point", "composition", "planned_evidence")


def normalized(text):
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


def suite_slots(document, version):
    require(isinstance(document, dict) and type(document.get("version")) is int and document["version"] == version,
            "轮播记录版本与当前版本不一致")
    suites = document.get("suites")
    require(isinstance(suites, list) and suites, "没有轮播套图")
    by_variant = {}
    for suite in suites:
        variant = suite.get("variant")
        require(isinstance(variant, str) and normalized(variant) and variant not in by_variant, "套图规格为空或重复")
        slots = suite.get("slots")
        require(isinstance(slots, list) and slots, f"{variant} 缺轮播图位")
        by_number = {}
        for row in slots:
            slot = row.get("slot")
            require(type(slot) is int and slot > 0 and slot not in by_number, f"{variant} 图位无效或重复")
            by_number[slot] = row
        require(set(by_number) == set(range(1, len(by_number) + 1)), f"{variant} 图位不连续")
        by_variant[variant] = by_number
    return by_variant


def check_plan(directory, filename, version):
    file = artifact(directory, filename, {".json"})
    plan = read(file)
    suites = suite_slots(plan, version)
    scope = plan.get("scope")
    require(scope in {"full", "specified"}, "轮播策划须标明制作范围")
    if scope == "specified":
        basis = plan.get("scope_basis")
        require(isinstance(basis, str) and normalized(basis), "限定范围须登记本批适用依据")
    for variant, slots in suites.items():
        seen = {key: {} for key in DISTINCT_FIELDS}
        contexts = set()
        for slot, row in slots.items():
            for field, label in PLAN_FIELDS.items():
                value = row.get(field)
                require(isinstance(value, str) and normalized(value), f"{variant} 图位 {slot} 缺{label}")
                if field in seen:
                    key = normalized(value)
                    require(key not in seen[field], f"{variant} 图位 {slot} 的{label}重复，参见图位 {seen[field].get(key)}")
                    seen[field][key] = slot
            require(type(row.get("is_context_scene")) is bool, f"{variant} 图位 {slot} 缺场景类型")
            if row["is_context_scene"]:
                contexts.add(normalized(row["scene"]))
        if scope == "full":
            require(len(contexts) >= min(3, len(slots)), f"{variant} 完整轮播至少需要三个真实且不同的场景（按适用图数）")
    return file, suites


def check_review(directory, version, plan_ref, overview, review_name):
    require(plan_ref and plan_ref.get("version") == version and review_name, "先登记同版轮播策划和实际成图自查")
    plan_file, planned = check_plan(directory, plan_ref["path"], version)
    require(digest(plan_file) == plan_ref["sha256"], "轮播策划已变化，请重新登记和自查")
    path = artifact(directory, review_name, {".json"})
    report = read(path)
    reviewed = suite_slots(report, version)
    require(report.get("overview_sha256") == digest(overview)
            and report.get("plan_sha256") == plan_ref["sha256"], "轮播自查引用了其他总览或策划")
    checks = report.get("checks")
    require(isinstance(checks, dict) and all(checks.get(key) is True for key in QUALITY_CHECKS),
            "场景、构图、卖点、画面证据、产品保真或手机可读性自查尚未通过")
    require(planned.keys() == reviewed.keys(), "实际轮播与策划套图不一致")
    for variant, shots in reviewed.items():
        require(shots.keys() == planned[variant].keys(), f"{variant} 实际轮播未覆盖全部策划图位")
        used = set()
        observed = set()
        for slot, row in shots.items():
            evidence = row.get("observed_evidence")
            require(row.get("verdict") == "pass" and isinstance(evidence, str) and normalized(evidence),
                    f"{variant} 图位 {slot} 需复核实际成图中的卖点证据")
            evidence_key = normalized(evidence)
            require(evidence_key not in observed, f"{variant} 图位 {slot} 的成图卖点证据重复")
            observed.add(evidence_key)
            image = artifact(directory, path.parent / row["image"], IMAGE_TYPES)
            checksum = digest(image)
            require(checksum == row.get("sha256"), f"{variant} 图位 {slot} 的成图已变化，请重做自查")
            require(image != overview and checksum not in used, f"{variant} 图位 {slot} 重复使用同一成图或总览")
            used.add(checksum)
    return reference(path)
