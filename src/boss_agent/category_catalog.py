"""筛选类目的标准名、别名和关联词。"""

from functools import cache
import json
from pathlib import Path


@cache
def load_category_catalog() -> dict:
    path = Path(__file__).resolve().parents[2] / "knowledge" / "category_catalog.json"
    return json.loads(path.read_text(encoding="utf-8"))


def list_category_names() -> list[str]:
    return [item["name"] for item in load_category_catalog()["categories"]]


def normalize_category_name(name: str) -> str:
    name = "".join(name.split())
    # 只有标准名和别名可以改写用户输入，避免把细分要求扩大到整个类目。
    for item in load_category_catalog()["categories"]:
        if any(name.casefold() == alias.casefold() for alias in (item["name"], *item["aliases"])):
            return item["name"]
    return name


def expand_category_terms(categories: list[str]) -> list[str]:
    catalog = {item["name"]: item for item in load_category_catalog()["categories"]}
    terms = []
    for name in dict.fromkeys(map(normalize_category_name, categories)):
        if not name:
            continue
        terms.append(name)
        if item := catalog.get(name):
            terms.extend(item["aliases"])
            terms.extend(item["keywords"])
            terms.extend(item["brands"])
    return list(dict.fromkeys(terms))


def category_for_term(term: str) -> str | None:
    name = normalize_category_name(term)
    for item in load_category_catalog()["categories"]:
        if name == item["name"] or any(
            name.casefold() == word.casefold() for word in (*item["keywords"], *item["brands"])
        ):
            return item["name"]
    return None


if __name__ == "__main__":
    print(load_category_catalog()["version"], list_category_names())
    for example in ["护肤", "宠物", "unove"]:
        print(example, normalize_category_name(example), category_for_term(example), expand_category_terms([example]))
