# -*- coding: utf-8 -*-
"""经验门槛：用画像里写明的真实履历，核对 JD 里的硬性经验要求。

只看描述文本（``jd`` 正文，或调用方放在 ``desc`` 里的任职要求）。
岗位名和技能标签一般不参与这条门槛——标题里的「售前」「法务总监」是在招的岗位，
不是「候选人必须已经做过」。例外：标题里点到 AI 开发 / AI Infra（本人没做过的职能），
按硬性经验要求排除。

硬性要求对不上就排除。带「优先 / 加分 / 更佳」的只扣少量分，不排除。
简历没写清、或自述和任职对不上的能力，不放进画像的 ``held``，这里就当没有。
"""
from __future__ import annotations

import re

# 每条未命中的「优先/加分」扣这么多分，封顶，避免把本来该推的岗位直接压到阈值下。
SOFT_PENALTY = 3.0
SOFT_PENALTY_CAP = 6.0

# 从要求短语两头剥掉、不算「另一项能力」的字。
# 不包含「项目 / 科技 / 产品 / 管理」这类会改变含义的词。
_FILLERS = (
    "及以上", "以上", "不少于", "至少", "相关", "从业", "工作", "经验", "背景",
    "经历", "岗位", "职位", "行业", "领域", "方向", "方面", "条线", "部门",
    "业务", "年限", "丰富", "扎实", "实际", "实战", "成功", "一线", "深入",
    "较强", "相应", "对口", "同等", "专职", "左右", "以上工作", "的",
)

# 没有点名角色/行业时，拿职业生涯总年限去比。
_GENERIC_SUBJECTS = {
    "", "工作", "社会", "社会工作", "全职", "全职工作", "相关工作", "不限", "从业",
}

# 「同岗位」对着职位名称里的角色/职能，不把行业词（银行、金融）算进去。
_SAME_ROLE_SUBJECTS = {
    "同岗位", "本岗位", "该岗位", "相关岗位", "对口岗位", "同等职位",
    "相似岗位", "类似岗位", "该职位", "本职位", "相同岗位",
}

_SOFT_RE = re.compile(r"优先|加分|更佳|更优|尤佳|为佳")
_NEG_RE = re.compile(r"不要求|无需|不需要|不作要求|不强制|非必须|非硬性|可不具备")
_DUTY_RE = re.compile(
    r"^(?:岗位职责|工作职责|职责|负责|参与|协助|主导|推动|完成|制定|承接|处理|开展|组织|协调|维护|能够|独立)"
)
_YEAR_RE = re.compile(r"(\d+(?:\.\d+)?)\s*年(?:以上|及以上)?")
_CN_YEAR_RE = re.compile(r"([一二三四五六七八九十两]{1,3})\s*年(?:以上|及以上)?")
_REQ_RE = re.compile(
    r"(?:必须具备|需具备|应具备|须具备|硬性要求|必须|务必|需要|须要|要求具备|要求|具备|拥有|有过|有)"
    r"(?P<body>.{1,40}?)(?:工作经验|项目经验|行业经验|工作背景|工作经历|经验|背景|经历)"
)
_YEAR_LEAD_RE = re.compile(
    r"(?P<years>\d+(?:\.\d+)?|[一二三四五六七八九十两]{1,3})\s*年(?:以上|及以上)?"
    r"(?P<body>.{0,30}?)(?:工作经验|项目经验|行业经验|经验)"
)

# 代码里的经验目录：JD 里点到这些说法才算「看懂了这条要求」。
# 画像 held 里没有的 id，一律当候选人没有。年限写在画像里，不写在这里。
CATALOG = [
    {"id": "product_manager", "kind": "role", "label": "产品经理",
     "aliases": ["财富产品经理", "金融产品经理", "私人银行产品经理", "理财产品经理",
                 "产品经理", "产品负责人", "产品管理", "产品策划"]},
    # 比「产品经理」更长，避免财富产品经理经历去认互联网 / ToB / SaaS 产品岗。
    {"id": "internet_product", "kind": "role", "label": "互联网/ToB产品",
     "aliases": ["互联网产品经理", "互联网产品", "tob产品经理", "tob产品",
                 "saas产品经理", "saas产品", "b端产品经理", "b端产品"]},
    {"id": "presales", "kind": "role", "label": "售前",
     "aliases": ["售前顾问", "售前工程师", "售前咨询", "售前"]},
    {"id": "solution", "kind": "role", "label": "解决方案",
     "aliases": ["行业解决方案", "解决方案", "方案专家"]},
    {"id": "solution_architect", "kind": "role", "label": "解决方案架构",
     "aliases": ["解决方案架构师", "解决方案架构", "方案架构"]},
    {"id": "business_architect", "kind": "role", "label": "业务架构",
     "aliases": ["业务架构师", "业务架构"]},
    {"id": "it_architect", "kind": "role", "label": "系统架构",
     "aliases": ["系统架构", "技术架构", "it架构", "架构师"]},
    {"id": "project_management", "kind": "role", "label": "项目管理",
     "aliases": ["项目管理", "项目经理"]},
    # 「开发经验 / 研发经验」只认裸说法。AI / 大模型开发是更长的另一条，
    # 不能靠这段把「AI开发经验」认成做过软件开发。
    {"id": "software_dev", "kind": "role", "label": "软件开发",
     "aliases": ["软件开发", "软件研发", "开发经验", "研发经验", "程序员", "编程"]},
    {"id": "fde", "kind": "role", "label": "前沿部署",
     "aliases": ["前沿部署", "forwarddeployed", "fde"]},
    {"id": "implementation", "kind": "role", "label": "实施交付",
     "aliases": ["实施顾问", "实施经理", "驻场实施", "驻场交付", "实施经验"]},
    {"id": "consulting", "kind": "role", "label": "咨询",
     "aliases": ["管理咨询", "数字化咨询", "战略咨询", "咨询顾问", "咨询公司"]},
    {"id": "tob_saas", "kind": "industry", "label": "ToB SaaS",
     "aliases": ["tobsaas", "b端saas", "企业级saas", "tob的saas"]},
    {"id": "saas", "kind": "industry", "label": "SaaS",
     "aliases": ["saas"]},
    {"id": "llm_delivery", "kind": "function", "label": "大模型应用落地",
     "aliases": ["大模型项目落地", "大模型应用落地", "大模型落地", "大模型项目",
                 "aigc应用落地", "aigc项目落地", "aigc落地", "ai项目落地", "llm应用落地"]},
    # 只认「有大模型经验 / 了解大模型」。开发、Infra、训练、算法不能用这条顶上。
    {"id": "llm", "kind": "function", "label": "大模型",
     "aliases": ["人工智能大模型", "生成式ai", "大模型", "aigc", "llm"]},
    {"id": "vibe_coding", "kind": "function", "label": "AI辅助开发",
     "aliases": ["ai辅助开发", "ai辅助编程", "vibecoding", "vibe coding"]},
    # 默认画像不持有。大模型应用开发并进这里，不再单独用 llm_app_dev 认成「做过」。
    {"id": "ai_dev", "kind": "role", "label": "AI开发/研发",
     "aliases": ["人工智能应用开发", "人工智能系统开发", "人工智能开发", "人工智能研发",
                 "大模型应用开发", "llm应用开发", "大模型开发", "llm开发",
                 "深度学习开发", "机器学习开发", "智能体开发", "agent开发",
                 "ai应用开发", "ai系统开发", "ai工程", "ai开发", "ai研发"]},
    {"id": "ai_infra", "kind": "function", "label": "AI Infra/算力基础设施",
     "aliases": ["ai基础设施", "算力基础设施", "ai infra", "智算中心", "算力集群",
                 "gpu集群", "推理优化", "推理加速", "推理引擎", "模型部署", "智算"]},
    # 应用落地和 vibe coding 不能拿来认训练、微调、预训练或算法岗。
    {"id": "model_training", "kind": "function", "label": "模型训练/微调/预训练",
     "aliases": ["大模型微调", "模型微调", "指令微调", "微调",
                 "大模型训练", "模型预训练", "模型训练", "预训练", "参数训练"]},
    {"id": "algorithm", "kind": "role", "label": "算法",
     "aliases": ["算法工程师", "算法研究", "算法"]},
    # 小程序 / 网站和数字化产品落地是另一类交付，不能拿来认大模型或 AIGC。
    {"id": "mini_program", "kind": "function", "label": "小程序/网站",
     "aliases": ["微信小程序开发", "微信小程序", "小程序开发", "小程序",
                 "网站开发", "网站建设", "网页开发"]},
    {"id": "digital_product_delivery", "kind": "function", "label": "数字化产品落地",
     "aliases": ["数字化产品落地", "数字化产品"]},
    {"id": "bank_tech", "kind": "function", "label": "银行科技",
     "aliases": ["银行科技部门", "银行信息科技", "银行科技部", "银行科技", "银行it", "行内科技"]},
    {"id": "inhouse_legal", "kind": "role", "label": "企业法务",
     "aliases": ["企业法务", "公司法务", "甲方法务", "企业法律顾问", "法务顾问"]},
    {"id": "compliance", "kind": "function", "label": "合规",
     "aliases": ["合规管理", "合规经验", "合规工作", "合规岗位", "合规从业", "合规"]},
    {"id": "aml", "kind": "function", "label": "反洗钱",
     "aliases": ["反洗钱", "aml"]},
    {"id": "pe_fund", "kind": "industry", "label": "私募",
     "aliases": ["私募基金", "私募股权", "私募从业", "私募投资", "私募"]},
    {"id": "post_loan_legal", "kind": "role", "label": "贷后法务",
     "aliases": ["公司贷后法务", "贷后法务岗位", "贷后法务", "贷后处置"]},
    {"id": "data_compliance", "kind": "function", "label": "数据合规",
     "aliases": ["数据合规", "个人信息保护"]},
    {"id": "npl", "kind": "function", "label": "不良资产处置",
     "aliases": ["不良资产处置", "不良资产", "不良处置", "债权处置",
                 "催收处置", "贷后管理", "贷后"]},
    {"id": "litigation", "kind": "function", "label": "诉讼",
     "aliases": ["争议解决", "诉讼", "出庭"]},
    {"id": "debt_restructuring", "kind": "function", "label": "债务重组",
     "aliases": ["债务重组"]},
    {"id": "contract_review", "kind": "function", "label": "合同审查",
     "aliases": ["合同审查", "合同起草", "合同管理"]},
    {"id": "external_counsel", "kind": "role", "label": "法律顾问",
     "aliases": ["常年法律顾问", "外部法律顾问", "法律顾问"]},
    {"id": "lawyer", "kind": "role", "label": "律师/律所",
     "aliases": ["律师事务所", "律师执业", "执业律师", "律师工作", "律所", "律师"]},
    {"id": "bank", "kind": "industry", "label": "银行",
     "aliases": ["股份制银行", "银行业", "银行从业", "股份行", "银行"]},
    {"id": "private_banking", "kind": "function", "label": "私人银行",
     "aliases": ["私人银行", "私行", "私银"]},
    {"id": "wealth", "kind": "function", "label": "财富管理",
     "aliases": ["财富管理", "财富业务", "零售财富"]},
    {"id": "securities", "kind": "industry", "label": "证券",
     "aliases": ["证券行业", "证券"]},
    # 证券公司任职和「做过证券业务」分开。法务画像只有后者。
    {"id": "securities_firm", "kind": "industry", "label": "证券从业",
     "aliases": ["证券从业", "证券公司", "券商"]},
    {"id": "securities_investment", "kind": "function", "label": "证券投资",
     "aliases": ["标准化证券投资", "证券投资"]},
    {"id": "insurance", "kind": "industry", "label": "保险",
     "aliases": ["保险行业", "保险从业", "寿险", "财险", "银保", "保险"]},
    {"id": "financial_institution", "kind": "industry", "label": "金融机构",
     "aliases": ["持牌金融机构", "金融机构", "持牌机构", "持牌金融"]},
    {"id": "finance", "kind": "industry", "label": "金融",
     "aliases": ["金融行业", "金融从业", "金融业", "金融"]},
    {"id": "family_trust", "kind": "function", "label": "家族信托",
     "aliases": ["家族信托", "家族财富"]},
    {"id": "family_office", "kind": "industry", "label": "家族办公室",
     "aliases": ["家族办公室", "家办"]},
    {"id": "equity_investment", "kind": "industry", "label": "股权投资",
     "aliases": ["股权投资基金", "股权投资"]},
    {"id": "high_net_worth", "kind": "function", "label": "高净值",
     "aliases": ["高净值客户", "高净值"]},
    {"id": "digitalization", "kind": "function", "label": "数字化",
     "aliases": ["数字化转型", "数字化项目", "数字化落地", "数字化"]},
    {"id": "people_management", "kind": "function", "label": "团队管理",
     "aliases": ["团队管理", "人员管理", "管理团队", "带团队", "管理"]},
    {"id": "sales_management", "kind": "role", "label": "销售管理",
     "aliases": ["销售管理"]},
    {"id": "software_delivery", "kind": "function", "label": "软件交付",
     "aliases": ["软件交付", "项目交付", "系统交付"]},
    {"id": "investor_suitability", "kind": "function", "label": "投资者适当性",
     "aliases": ["投资者适当性", "适当性管理", "销售适当性"]},
    {"id": "sales_compliance", "kind": "function", "label": "销售合规",
     "aliases": ["销售合规"]},
    {"id": "cross_border", "kind": "function", "label": "跨境",
     "aliases": ["跨境业务", "跨境金融", "跨境"]},
    {"id": "asset_management", "kind": "function", "label": "资管",
     "aliases": ["资产管理", "资产证券化", "资管"]},
    {"id": "financial_product", "kind": "function", "label": "金融产品",
     "aliases": ["金融产品", "理财产品", "财富产品"]},
    {"id": "investment_advisor", "kind": "role", "label": "投资顾问",
     "aliases": ["投资顾问", "投顾"]},
    {"id": "securities_it", "kind": "function", "label": "信息技术",
     "aliases": ["营业部信息技术", "信息技术"]},
]


def fold(text: str) -> str:
    """大小写、空白抹平，方便 ToB SaaS 这类写法对齐。"""
    raw = (text or "").strip().lower()
    raw = raw.replace("to-b", "tob").replace("to_b", "tob").replace("to b", "tob")
    return re.sub(r"[\s\u3000._]+", "", raw)


def _cn_years(token: str) -> float | None:
    table = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9}
    token = token.strip()
    if token == "十":
        return 10
    if token.startswith("十") and len(token) == 2 and token[1] in table:
        return 10 + table[token[1]]
    if token.endswith("十") and len(token) == 2 and token[0] in table:
        return table[token[0]] * 10
    if "十" in token and len(token) == 3 and token[0] in table and token[2] in table:
        return table[token[0]] * 10 + table[token[2]]
    if token in table:
        return table[token]
    return None


def _fmt_years(value) -> str:
    if value is None:
        return ""
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:g}"


def _years_ok(held, required) -> bool:
    if required is None:
        return True
    if held is None:
        return False
    return float(held) + 1e-9 >= float(required)


def _strip_fillers(text: str) -> str:
    for token in sorted((_FILLERS), key=len, reverse=True):
        text = text.replace(token, "")
    return text


def _substantive(text: str) -> bool:
    """剩下的字还像一项具体能力，而不是「行业 / 工作」这类空词。"""
    cleaned = _strip_fillers(text)
    cleaned = re.sub(r"[\s，,、/|（）()【】\[\]·\-]+", "", cleaned)
    cjk = re.findall(r"[\u4e00-\u9fff]", cleaned)
    latin = re.findall(r"[a-z0-9]", cleaned)
    return len(cjk) >= 2 or len(latin) >= 2


def requirement_text(job: dict) -> str:
    """经验门槛只读描述。desc 今天常常只是行业名，jd 才是正文。"""
    parts = []
    for key in ("jd", "desc"):
        value = str(job.get(key) or "").strip()
        if value and value not in parts:
            parts.append(value)
    return "\n".join(parts)


def coverage_of(job: dict) -> str:
    """jd：正文里真有任职要求；list：只有列表上的行业/技能；none：空。

    行业名本身不会带「经验 / 任职」。描述里一旦出现这些字，就按 JD 正文算，
    避免短句「必须具备售前经验」被误标成「只看了列表」。
    """
    jd = str(job.get("jd") or "").strip()
    desc = str(job.get("desc") or "").strip()
    if jd and (len(jd) >= 40 or re.search(r"经验|从业|任职|背景", jd)):
        return "jd"
    if desc and re.search(r"经验|从业背景|从业经历|任职", desc):
        return "jd"
    if jd or desc or job.get("tags"):
        return "list"
    return "none"


def _clauses(text: str) -> list[str]:
    chunks: list[str] = []
    for block in re.split(r"[。；;\n]+", text):
        for piece in re.split(r"[，,]", block):
            piece = re.sub(
                r"^\s*(?:\d+\s*[、.．\)]|[（(]\d+[）)]|[-•*])\s*", "", piece.strip()
            )
            piece = re.sub(r"^(?:任职要求|任职资格|岗位要求|招聘要求|要求如下)[:：]?\s*", "", piece)
            if piece:
                chunks.append(piece)
    return chunks


def _parse_years(blob: str) -> float | None:
    matched = _YEAR_RE.search(blob)
    if matched:
        number = float(matched.group(1))
        return number if 0 < number <= 40 else None
    matched = _CN_YEAR_RE.search(blob)
    if not matched:
        return None
    number = _cn_years(matched.group(1))
    if number is None or not (0 < number <= 40):
        return None
    return float(number)


def _clean_body(body: str) -> str:
    body = _YEAR_RE.sub("", body)
    body = _CN_YEAR_RE.sub("", body)
    body = re.sub(r"^(?:具备|拥有|有过|有)", "", body.strip())
    body = body.strip(" ：:，,、-/")
    changed = True
    while changed and body:
        changed = False
        for token in ("以上", "及以上", "相关", "至少", "不少于"):
            if body.startswith(token):
                body = body[len(token):].strip()
                changed = True
    return body.strip()


def _extract_requirement(clause: str) -> tuple[str, float | None] | None:
    """返回 (要求对象, 最低年限)。不是经验要求就返回 None。"""
    matched = _REQ_RE.search(clause)
    if matched:
        return _clean_body(matched.group("body")), _parse_years(clause)
    matched = _YEAR_LEAD_RE.search(clause)
    if matched:
        years = _parse_years(matched.group(0))
        return _clean_body(matched.group("body")), years
    return None


def _build_index(cfg: dict) -> tuple[list[tuple[str, str]], dict, dict, float | None]:
    """别名表（长的在前）、概念、held 年限、职业生涯总年限。"""
    concepts = {item["id"]: {
        "id": item["id"],
        "kind": item["kind"],
        "label": item["label"],
        "aliases": list(item["aliases"]),
    } for item in CATALOG}
    experience = cfg.get("experience") if isinstance(cfg.get("experience"), dict) else {}
    held: dict[str, float | None] = {}
    profile_aliases: set[str] = set()
    for item in experience.get("held") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        cid = str(item["id"])
        held[cid] = item.get("years")
        if cid not in concepts:
            concepts[cid] = {
                "id": cid,
                "kind": item.get("kind") or "function",
                "label": item.get("label") or cid,
                "aliases": [],
            }
        if item.get("label"):
            concepts[cid]["label"] = str(item["label"])
        for alias in item.get("aliases") or []:
            folded = fold(str(alias))
            if not folded:
                continue
            concepts[cid]["aliases"].append(str(alias))
            profile_aliases.add(folded)
    ranked: list[tuple[str, str, int]] = []
    for cid, concept in concepts.items():
        seen_alias: set[str] = set()
        for alias in concept["aliases"]:
            folded = fold(alias)
            if not folded or folded in seen_alias:
                continue
            seen_alias.add(folded)
            # 画像里手写的别名优先于同长度的内置别名，方便把某条要求改判为「有」。
            priority = 0 if folded in profile_aliases else 1
            ranked.append((folded, cid, priority))
    ranked.sort(key=lambda row: (-len(row[0]), row[2]))
    unique: list[tuple[str, str]] = []
    used: set[str] = set()
    for folded, cid, _priority in ranked:
        if folded in used:
            continue
        used.add(folded)
        unique.append((folded, cid))
    years_total = experience.get("years_total")
    return unique, concepts, held, years_total


def _find_spans(text: str, aliases: list[tuple[str, str]]) -> list[tuple[int, int, str]]:
    """最长别名先占位；一样长时靠左的先占。

    「AI开发经验」里既有「AI开发」也有「开发经验」。若短的后缀先占住，
    软件开发就会把 AI 开发认成已经做过。
    """
    occurrences: list[tuple[int, int, int, str]] = []
    for alias, cid in aliases:
        if not alias:
            continue
        start = 0
        while True:
            index = text.find(alias, start)
            if index < 0:
                break
            occurrences.append((len(alias), index, index + len(alias), cid))
            start = index + 1
    occurrences.sort(key=lambda item: (-item[0], item[1]))
    occupied: list[tuple[int, int]] = []
    found: list[tuple[int, int, str]] = []
    for _length, index, end, cid in occurrences:
        if any(not (end <= left or index >= right) for left, right in occupied):
            continue
        occupied.append((index, end))
        found.append((index, end, cid))
    return found


# 标题里的售前 / 解决方案架构师仍是在招的岗位。这两条是本人明确没做过的职能，
# 出现在岗位名上就按硬性经验要求排除。
_TITLE_GATE_IDS = frozenset({"ai_dev", "ai_infra"})


def _title_gate_misses(title: str, model: "_Model") -> list[dict]:
    misses = []
    seen: set[str] = set()
    for _start, _end, cid in _find_spans(fold(title), model.aliases):
        if cid not in _TITLE_GATE_IDS or cid in seen:
            continue
        seen.add(cid)
        if cid in model.held and _years_ok(model.held.get(cid), None):
            continue
        label = model.label(cid)
        misses.append({
            "label": label,
            "id": cid,
            "years_required": None,
            "years_held": model.held.get(cid),
            "text": _miss_text(label, None, model.held.get(cid), cid in model.held),
            "phrase": "岗位名：" + title[:36],
        })
    return misses


def _remainder(text: str, spans: list[tuple[int, int, str]]) -> str:
    chars = list(text)
    for start, end, _cid in spans:
        for index in range(start, end):
            chars[index] = ""
    return "".join(chars)


class _Model:
    def __init__(self, cfg: dict):
        self.aliases, self.concepts, self.held, self.years_total = _build_index(cfg)

    def label(self, cid: str) -> str:
        return self.concepts.get(cid, {}).get("label") or cid

    def kind(self, cid: str) -> str:
        return self.concepts.get(cid, {}).get("kind") or "function"


def _miss_text(label: str, required, held_years, held: bool) -> str:
    if required is None:
        return f"{label}（简历无此经历）"
    need = _fmt_years(required)
    if not held:
        return f"{label}（要求{need}年，简历无此经历）"
    if held_years is None:
        return f"{label}（要求{need}年，简历未写明年限）"
    return f"{label}（要求{need}年，简历约{_fmt_years(held_years)}年）"


def _eval_piece(piece: str, required, model: _Model) -> tuple[str, list[dict]]:
    folded = fold(piece)
    # 「相关岗位」要先于剥「相关」，否则会剩一个「岗位」对不上同岗位表。
    if folded in _SAME_ROLE_SUBJECTS:
        return "same_role", []
    for token in ("及以上", "以上", "相关"):
        if folded.startswith(token):
            folded = folded[len(token):]
    if not folded or folded in _GENERIC_SUBJECTS:
        if required is None:
            return "ignore", []
        ok = _years_ok(model.years_total, required)
        info = {
            "label": "工作年限",
            "years_required": required,
            "years_held": model.years_total,
            "text": _miss_text("工作年限", required, model.years_total, model.years_total is not None),
        }
        return ("pass" if ok else "miss"), [info]
    spans = _find_spans(folded, model.aliases)
    if not spans:
        return "ignore", []
    concepts = list(dict.fromkeys(cid for _s, _e, cid in spans))
    if _substantive(_remainder(folded, spans)):
        label = piece.strip() or model.label(concepts[0])
        return "miss", [{
            "label": label,
            "years_required": required,
            "years_held": None,
            "text": f"{label}（简历无此经历）",
            "partial": True,
        }]
    failures = []
    passes = []
    for cid in concepts:
        label = model.label(cid)
        owned = cid in model.held
        held_years = model.held.get(cid)
        info = {
            "label": label,
            "id": cid,
            "years_required": required,
            "years_held": held_years,
            "text": _miss_text(label, required, held_years, owned),
        }
        if owned and _years_ok(held_years, required):
            passes.append(info)
        else:
            failures.append(info)
    if failures:
        return "miss", failures
    return "pass", passes


def _eval_subject(subject: str, required, model: _Model) -> tuple[str, list[dict]]:
    verdict = "ignore"
    infos: list[dict] = []
    for alternative in re.split(r"或者|或", subject):
        parts = [part for part in re.split(r"[、和及与]", alternative) if fold(part)]
        if not parts:
            parts = [alternative]
        saw_pass = False
        saw_miss = False
        saw_same = False
        pass_infos: list[dict] = []
        miss_infos: list[dict] = []
        for part in parts:
            part_verdict, part_infos = _eval_piece(part, required, model)
            if part_verdict == "miss":
                saw_miss = True
                miss_infos.extend(part_infos)
            elif part_verdict == "pass":
                saw_pass = True
                pass_infos.extend(part_infos)
            elif part_verdict == "same_role":
                saw_same = True
        if saw_miss:
            alt_verdict, alt_infos = "miss", miss_infos
        elif saw_pass:
            alt_verdict, alt_infos = "pass", pass_infos
        elif saw_same:
            alt_verdict, alt_infos = "same_role", []
        else:
            alt_verdict, alt_infos = "ignore", []
        if alt_verdict == "pass":
            return "pass", alt_infos
        if alt_verdict == "miss":
            verdict, infos = "miss", alt_infos
        elif alt_verdict == "same_role" and verdict == "ignore":
            verdict = "same_role"
    return verdict, infos


def _same_role_verdict(title: str, required, model: _Model) -> tuple[str, list[dict]]:
    """同岗位：职位名里点到的角色/职能都要在履历里，行业词不算。"""
    spans = _find_spans(fold(title), model.aliases)
    concepts = []
    for _start, _end, cid in spans:
        if model.kind(cid) in {"role", "function"} and cid not in concepts:
            concepts.append(cid)
    if not concepts:
        return "ignore", []
    misses = []
    passes = []
    for cid in concepts:
        owned = cid in model.held
        held_years = model.held.get(cid)
        label = model.label(cid)
        info = {
            "label": label,
            "id": cid,
            "years_required": required,
            "years_held": held_years,
            "text": "同岗位·" + _miss_text(label, required, held_years, owned),
        }
        if owned and _years_ok(held_years, required):
            passes.append(info)
        else:
            misses.append(info)
    if misses:
        return "miss", misses
    return "pass", passes


def _empty(job: dict) -> dict:
    return {
        "summary": "",
        "exclude_reason": "",
        "hard_misses": [],
        "matches": [],
        "soft_misses": [],
        "penalty": 0.0,
        "penalty_reason": "",
        "coverage": coverage_of(job),
        "unrecognized": [],
    }


def _summary(matches, soft_misses, penalty: float, coverage: str) -> str:
    note = _coverage_note(coverage)
    bits = []
    for item in matches:
        required = item.get("years_required")
        if required:
            held = item.get("years_held")
            held_text = f"简历约{_fmt_years(held)}年" if held is not None else "简历有，年限未单列"
            bits.append(f"{item['label']} 匹配（要求{_fmt_years(required)}年，{held_text}）")
        else:
            bits.append(f"{item['label']} 匹配")
    for item in soft_misses:
        bits.append(f"{item['label']} 优先未覆盖")
    if not bits:
        return f"经验要求：未识别到硬性门槛（{note}）"
    suffix = f"，共-{_fmt_years(penalty)}分" if penalty else ""
    return f"经验要求：{'；'.join(bits)}（{note}{suffix}）"


def _coverage_note(coverage: str) -> str:
    return {
        "jd": "描述已核对",
        "list": "仅列表字段，JD正文未拉取",
        "none": "没有描述文本",
    }[coverage]


def evaluate_experience(job: dict, cfg: dict) -> dict:
    """核对一条岗位。没有 ``experience`` 配置时不拦截（方便旧测试夹具）。"""
    if not isinstance(cfg.get("experience"), dict):
        return _empty(job)
    text = requirement_text(job)
    coverage = coverage_of(job)
    model = _Model(cfg)
    title_misses = _title_gate_misses(str(job.get("title") or ""), model)
    if not text or not re.search(r"经验|背景|经历", text):
        result = _empty(job)
        result["coverage"] = coverage
        if title_misses:
            result["hard_misses"] = title_misses
            result["exclude_reason"] = "经验不符：" + "、".join(
                item["text"] for item in title_misses[:3]
            )
            result["summary"] = (
                "经验要求："
                + "；".join(item["text"] for item in title_misses[:3])
                + f"（{_coverage_note(coverage)}）"
            )
        else:
            result["summary"] = _summary([], [], 0.0, coverage)
        return result

    matches: list[dict] = []
    hard_misses: list[dict] = []
    soft_misses: list[dict] = []
    unrecognized: list[str] = []
    seen_match: set[str] = set()
    seen_hard: set[str] = set()
    seen_soft: set[str] = set()

    for clause in _clauses(text):
        if _NEG_RE.search(clause):
            continue
        if _DUTY_RE.search(clause) and not re.search(r"必须|需要|应具备|需具备|须具备|硬性", clause):
            continue
        extracted = _extract_requirement(clause)
        if not extracted:
            continue
        subject, required = extracted
        if not subject and required is None:
            continue
        soft = bool(_SOFT_RE.search(clause))
        verdict, infos = _eval_subject(subject, required, model)
        if verdict == "same_role":
            verdict, infos = _same_role_verdict(str(job.get("title") or ""), required, model)
        if verdict == "ignore" or not infos:
            if subject and fold(subject) not in _GENERIC_SUBJECTS:
                unrecognized.append(clause[:40])
            continue
        for info in infos:
            info = dict(info)
            info["phrase"] = clause[:42]
            key = info.get("label") or subject
            if verdict == "pass":
                if key not in seen_match:
                    seen_match.add(key)
                    matches.append(info)
                continue
            if soft:
                if key not in seen_soft:
                    seen_soft.add(key)
                    soft_misses.append(info)
                continue
            if key not in seen_hard:
                seen_hard.add(key)
                hard_misses.append(info)

    for info in title_misses:
        key = info.get("label") or ""
        if key in seen_hard:
            continue
        seen_hard.add(key)
        hard_misses.append(info)

    penalty = 0.0
    penalty_reason = ""
    if soft_misses and not hard_misses:
        penalty = min(SOFT_PENALTY_CAP, SOFT_PENALTY * len(soft_misses))
        labels = "、".join(item["label"] for item in soft_misses[:3])
        penalty_reason = f"经验加分项未覆盖：{labels}（-{_fmt_years(penalty)}）"

    exclude_reason = ""
    if hard_misses:
        exclude_reason = "经验不符：" + "、".join(item["text"] for item in hard_misses[:3])

    return {
        "summary": _summary(matches, soft_misses, penalty, coverage),
        "exclude_reason": exclude_reason,
        "hard_misses": hard_misses,
        "matches": matches,
        "soft_misses": soft_misses,
        "penalty": penalty,
        "penalty_reason": penalty_reason,
        "coverage": coverage,
        "unrecognized": unrecognized[:6],
    }
