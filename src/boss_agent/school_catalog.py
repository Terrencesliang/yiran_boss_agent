"""按教育部公布的轮次核验院校。普通高校名录只用于区分未入选与无法识别。"""

import json
import re
import unicodedata
from importlib.resources import files


CATALOG = json.loads(files("boss_agent").joinpath("double_first_class_universities.json").read_text(encoding="utf-8"))
VERSION = CATALOG["version"]
DOUBLE_FIRST_CLASS = "双一流院校"


def normalize_school(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).split())


_REGIONS = {name: region for region, schools in CATALOG["other_schools"].items() for name in schools}
_REGIONS.update(CATALOG["universities"])
_NAMES = {normalize_school(name): name for name in _REGIONS}
_ALIASES = {normalize_school(alias): name for alias, name in CATALOG["aliases"].items()}


def describe_school(raw: str | None) -> dict:
    key = normalize_school(raw or "")
    name = _NAMES.get(key) or _ALIASES.get(key)
    included = name in CATALOG["universities"] if name else None
    return dict(name=name, region=_REGIONS.get(name), version=VERSION, source=CATALOG["source"],
                listed_as=CATALOG["listed_as"].get(name, name) if included else None,
                method="exact" if key in _NAMES else "alias" if name else None, included=included)


def school_in_text(name: str, text: str, start: int, end: int) -> bool:
    """用原文而非模型截短的引文检查校名边界，避免把独立学院认作母校。"""
    for match in re.compile(re.escape(name)).finditer(text, start, end):
        before, after = text[:match.start()], text[match.end():]
        if re.search(r"[\u3400-\u9fff]\Z", before) and not before.endswith(("毕业于", "就读于", "教育经历")):
            continue
        if re.match(r"[ \t]+(?:[（(]|[\u3400-\u9fff]{0,15}(?:学院|校区|分校|大学))", after):
            continue
        if re.match(r"[\u3400-\u9fff（(]", after) and not after.startswith(
            ("本科", "专科", "大专", "硕士", "博士", "全日制", "非全日制")
        ):
            continue
        return True
    return False


if __name__ == "__main__":
    for school in ("深大", "重庆移通学院", "南科大", "上海体育学院", "交大"):
        print(school, describe_school(school), school_in_text(school, school, 0, len(school)))
    print("截断校名", school_in_text("北京大学", "北京大学附属学院", 0, 4))
