
import os
from datetime import date
from boss_agent.experience_policy import GENERATE, jobs, recognize, request, total, validate
examples = ["天猫运营","天猫店长","Tmall Operations Manager","负责品牌天猫旗舰店日常经营","国内电商运营，负责淘宝天猫店铺运营","活动运营，负责天猫双十一活动策划执行","国内电商运营\n岗位标签：淘宝天猫运营\n负责店铺活动执行和付费推广","淘系运营","电商运营","淘宝店长，职责明确仅涉及淘宝","天猫旗舰店纯客服","天猫店铺纯美工","仅了解天猫运营流程","未负责天猫运营且无其他相关职责","仅任职最后6个月负责天猫运营"]
p=dict(target_experience="天猫运营",description="实际承担天猫运营，包括店铺经营、活动执行。明确任职可证明常规职责。",strictness="standard",dimensions=[dict(name="平台",requirement="required",concepts=["天猫"],aliases=["Tmall"]),dict(name="职责",requirement="required",concepts=["运营"],aliases=[])],related_concepts=[],exclusions=["纯美工","纯客服"])
s={"dom":"工作经历\n"+"\n".join(f"示例{chr(65+i)}公司 {x.splitlines()[0]} 2022.01-2023.12"+("\n"+"\n".join(x.splitlines()[1:]) if "\n" in x else "") for i,x in enumerate(examples))}
expected=["MATCH"]*7+["UNKNOWN"]*2+["NO_MATCH"]*5+["MATCH"]

cross = [
    ("抖音运营", "短视频平台负责人，负责抖店直播活动策划和店铺转化", "仅为视频剪辑，无运营职责"),
    ("跨境电商运营", "Amazon美国站店铺负责人，负责海外选品及投放", "只做国内线下门店收银"),
    ("电商设计", "视觉创意师，负责网店商品主图和详情页视觉设计", "仅对账和记账"),
    ("人力资源", "HRBP，负责人才招聘、组织发展和员工关系", "仅开发招聘系统，未参与招聘"),
    ("Python开发", "后端工程师，使用Python和FastAPI开发订单接口", "仅学习Python入门课程，未参与开发"),
    ("AI应用开发", "应用工程师，基于大模型API开发RAG问答系统", "仅使用聊天工具撰写文案，不开发软件"),
]


def benchmark():
    from boss_agent.job_agent import load_local_llm_env
    load_local_llm_env(override=True)
    model = os.getenv("BOSS_AGENT_LLM_MODEL")
    generated = validate(request(GENERATE, "2年以上天猫运营经验，1年以上团队管理经验", model)["policies"])
    print("generated", [item["target_experience"] for item in generated])
    batches = [(s, p, expected, [24]*7+[0]*7+[6])]
    for name, yes, no in cross:
        policy = dict(target_experience=name, description="实际任职或执行"+name+"对应职责，允许非标准职称",
                      strictness="standard", dimensions=[], related_concepts=[], exclusions=[])
        batches.append(({"ocr":f"工作经历\n甲公司 专员 2022.01-2023.12\n{yes}\n乙公司 专员 2024.01-2025.12\n{no}"},
                        policy, ["MATCH","NO_MATCH"], [24,0]))
    for run in ["cold", "warm"]:
        stats = dict(correct=0, tp=0, fp=0, fn=0, unknown=0, months=0, valid=0, quotes=0, calls=0, hits=0, ms=0)
        for src, policy, labels_, counts in batches:
            rows, metrics = recognize(jobs(src), policy, 1, model)
            stats["calls"] += metrics["calls"]
            stats["hits"] += metrics["hits"]
            stats["ms"] += metrics["elapsed_ms"]
            for row, truth, count in zip(rows, labels_, counts, strict=True):
                info = total([row],dict(operator="gte",value=24),date(2026,12,15))
                pred = row["decision"]
                if run=="cold":
                    print(policy["target_experience"], row["id"], truth, pred, info["confirmed_months"],row["reason"])
                stats["correct"] += pred == truth
                stats["tp"] += pred == truth == "MATCH"
                stats["fp"] += pred == "MATCH" and truth != "MATCH"
                stats["fn"] += pred != "MATCH" and truth == "MATCH"
                stats["unknown"] += pred in ("UNKNOWN", "CONFLICT")
                stats["months"] += info["confirmed_months"] == count and pred==truth
                for ref in row["evidence"]:
                    stats["quotes"] += 1
                    stats["valid"] += src[ref["source"]][ref["start"]:ref["end"]] == ref["quote"]
        print(run,stats,flush=True)


if __name__=="__main__":
    benchmark()
