"""bdiff 端到端演示：init → 首投 → 改代码 → 增量投影 → 白话diff。

mock LLM 内嵌（演示不依赖网络与API key）。
真实使用：配置 ~/.bdiff/config.toml 或环境变量 BDIFF_API_KEY/BDIFF_API_BASE/BDIFF_MODEL 后，
由 bdiff sync 直接调用GLM。
运行： python3 testdata/run_demo.py
"""
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent
REPO = ROOT / "demo-app"
MIRROR = ROOT / "demo-app.blang"

sys.path.insert(0, str(ROOT.parent / "src"))

from bdiff.commands.init import cmd_init  # noqa: E402
from bdiff.commands.sync import cmd_sync  # noqa: E402
from bdiff.commands.status import cmd_status  # noqa: E402
from bdiff.commands.view import cmd_diff  # noqa: E402
from bdiff.llm import LLMClient  # noqa: E402


class MockLLM(LLMClient):
    """按关键词返回预置白话（模拟GLM输出，内容是真实会产出的样子）。

    匹配规则：目标符号键优先（最具体）；文件名键只在总述请求时命中。
    """

    def __init__(self, answers):
        super().__init__("http://mock", "k", "mock")
        self.answers = answers

    def chat(self, system, user, response_json=True):
        for key, val in self.answers.items():
            if key.startswith("目标符号:") and key in user:
                return json.dumps(val, ensure_ascii=False)
        for key, val in self.answers.items():
            if not key.startswith("目标符号:") and key in user and "总述" in user:
                return json.dumps(val, ensure_ascii=False)
        raise AssertionError("mock未覆盖: " + user[:120])


ANSWERS_V2 = {
    "文件总述": None,  # 按文件名分流，见下面的 answers_for
}

PRISTINE_MATCHER = '''package com.ad.attribution;

import java.util.Map;

/**
 * 广告归因匹配器：把转化事件匹配到点击。
 * 一期只做手机号匹配与姓名匹配两条链路。
 */
public class Matcher {

    /** 手机号匹配的最小命中长度，低于此值视为脏数据直接丢弃 */
    private int phoneThreshold = 5;

    public Matcher(int phoneThreshold) {
        this.phoneThreshold = phoneThreshold;
    }

    /**
     * 按手机号匹配点击记录。
     */
    public ClickRecord matchOrderByPhone(String phone, Map<String, ClickRecord> clickIndex) {
        if (phone == null || phone.length() < phoneThreshold) {
            return null;
        }
        return clickIndex.get(phone);
    }

    /**
     * 按姓名兜底匹配：手机号匹配失败时使用。
     */
    public ClickRecord matchByName(String name, Map<String, ClickRecord> nameIndex) {
        if (name == null || name.isEmpty()) {
            return null;
        }
        ClickRecord hit = nameIndex.get(name);
        if (hit != null && hit.isExpired()) {
            return null;
        }
        return hit;
    }
}
'''

OVERVIEWS = {
    "Matcher.java": {"overview": "广告归因匹配器：把转化事件（订单）匹配回点击记录，一期有手机号与姓名两条链路，手机号优先、姓名兜底。"},
    "click_record.py": {"overview": "点击记录实体：归因链路里被匹配的对象，带7天有效期判断。"},
    "README.md": {"overview": "demo应用说明文档。"},
}

SECTIONS_V2 = {
    "Matcher": "核心匹配类。持有 phoneThreshold（手机号最小命中长度，低于它视为脏数据丢弃），构造时注入，两个匹配方法都依赖它。",
    "matchOrderByPhone": "手机号主链路。phone 为空或长度不足 phoneThreshold 时返回 null（宁可漏归因不可错归因），否则用 phone 直查 clickIndex。调用方是转化上报入口。",
    "matchByName": "姓名兜底链路。name 为空返回 null；命中 nameIndex 后还要过 isExpired() 检查，过期点击不算归因，防止7天外的老点击冒领转化。",
    "ClickRecord": "点击记录实体，被 Matcher 的两个匹配方法查表命中。",
    "__init__": "构造时保存 click_id、phone、clicked_at 三个字段，clicked_at 是有效期计算的基准。",
    "is_expired": "有效期判断：now - clicked_at 超过 expire_seconds（默认 EXPIRE_SECONDS=7天）即过期。Matcher.matchByName 用它拦截过期点击。",
}

SECTIONS_V3 = {
    "matchByName": (
        "姓名兜底链路。改前：name 只有是空字符串（name.isEmpty()）才拦截；改后：改用 name.trim().isEmpty()，"
        "纯空格的名字也会返回 null。命中 nameIndex 后仍要过 isExpired() 检查，过期点击不算归因。"
    ),
}


def run(cmd):
    p = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True)
    if p.returncode != 0:
        print("CMD失败:", " ".join(cmd), "\nSTDOUT:", p.stdout, "\nSTDERR:", p.stderr)
        raise SystemExit(1)


def git(*args):
    run(["git", "-C", str(REPO), *args])


def main():
    # 回到纯净v2：冒烟/上次运行可能改过文件，先恢复 pristine 内容再提交
    m = REPO / "src/main/java/com/ad/attribution/Matcher.java"
    m.write_text(PRISTINE_MATCHER)
    if MIRROR.exists():
        subprocess.run(["rm", "-rf", str(MIRROR)], check=True)
    git("add", "-A")
    git("-c", "user.email=d@d", "-c", "user.name=d", "commit", "-m", "v2: 当前状态", "--allow-empty")

    print("== 1. bdiff init（不调LLM，建骨架）")
    cmd_init(quiet=True, repo=REPO)

    print("== 2. bdiff sync --all（mock LLM 首投）")
    answers = {}
    for fname, ov in OVERVIEWS.items():
        answers[fname] = ov
    for sym, text in SECTIONS_V2.items():
        answers[f"目标符号: {sym}"] = {sym: text}
    rc = cmd_sync(all_files=True, client=MockLLM(answers), repo=REPO)
    print("   rc =", rc)

    print("== 3. 改代码：matchByName 增加纯空格拦截（未提交）")
    m = REPO / "src/main/java/com/ad/attribution/Matcher.java"
    m.write_text(m.read_text().replace(
        "if (name == null || name.isEmpty()) {",
        "if (name == null || name.trim().isEmpty()) {",
    ))

    print("== 4. bdiff sync（增量：只重写受影响小节）")
    answers3 = dict(answers)
    answers3["目标符号: matchByName"] = {"matchByName": SECTIONS_V3["matchByName"]}
    rc = cmd_sync(client=MockLLM(answers3), repo=REPO)
    print("   rc =", rc)

    print("== 5. 提交代码 v3（sync后再commit代码，镜像commit已先行）")
    git("-c", "user.email=d@d", "-c", "user.name=d", "commit", "-am", "v3: matchByName 拦截纯空格姓名")

    print("\n== 6. bdiff status")
    cmd_status(repo=REPO)

    print("\n== 7. bdiff diff（白话diff，这就是人要审的东西）")
    cmd_diff(repo=REPO)


if __name__ == "__main__":
    main()
