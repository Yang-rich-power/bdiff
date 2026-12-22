"""bdiff 端到端演示（影子git模型）：首跑建镜像 → 改代码 → 影子生成 → 白话diff。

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

from bdiff.commands.sync import cmd_sync  # noqa: E402
from bdiff.commands.status import cmd_status  # noqa: E402
from bdiff.commands.view import cmd_diff  # noqa: E402
from bdiff.llm import LLMClient  # noqa: E402


class MockLLM(LLMClient):
    """按关键词返回预置白话故事（模拟GLM输出 {overview, sections}）。"""

    def __init__(self, answers):
        super().__init__("http://mock", "k", "mock")
        self.answers = answers  # 文件名 → story dict

    def chat(self, system, user, response_json=True):
        for key, val in self.answers.items():
            if key in user:
                return json.dumps(val, ensure_ascii=False)
        raise AssertionError("mock未覆盖: " + user[:120])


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

STORY_V2 = {
    "overview": "广告归因匹配器：把转化事件（订单）匹配回点击记录，一期有手机号与姓名两条链路，手机号优先、姓名兜底。",
    "sections": {
        "手机号主链路": "`matchOrderByPhone`：phone 为空或长度不足 phoneThreshold（手机号最小命中长度，低于它视为脏数据丢弃）时返回 null——宁可漏归因不可错归因；否则用 phone 直查 clickIndex。",
        "姓名兜底链路": "`matchByName`：name 为空返回 null；命中 nameIndex 后还要过 isExpired() 检查（有效期判断，超过7天的老点击不算归因），防止过期点击冒领转化。",
    },
}

STORY_V3 = {
    "overview": STORY_V2["overview"],
    "sections": {
        "手机号主链路": STORY_V2["sections"]["手机号主链路"],
        "姓名兜底链路": (
            "`matchByName` 姓名兜底链路。改前：name 只有是空字符串（name.isEmpty()）才拦截；改后：改用 name.trim().isEmpty()，"
            "纯空格的名字也会返回 null。命中 nameIndex 后仍要过 isExpired() 检查，过期点击不算归因。"
        ),
    },
}


def run(cmd):
    p = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True)
    if p.returncode != 0:
        print("CMD失败:", " ".join(cmd), "\nSTDOUT:", p.stdout, "\nSTDERR:", p.stderr)
        raise SystemExit(1)


def git(*args):
    run(["git", "-C", str(REPO), *args])


def main():
    # 夹具自愈：重建干净的 demo-app（一次性演示仓库，历史可能被上次运行弄脏）
    if REPO.exists():
        subprocess.run(["rm", "-rf", str(REPO)], check=True)
    (REPO / "src/main/java/com/ad/attribution").mkdir(parents=True)
    (REPO / "src/main/java/com/ad/attribution/Matcher.java").write_text(PRISTINE_MATCHER)
    git("init", "-q")
    git("add", "-A")
    git("-c", "user.email=d@d", "-c", "user.name=d", "commit", "-qm", "v2: 当前状态")

    if MIRROR.exists():
        subprocess.run(["rm", "-rf", str(MIRROR)], check=True)

    print("== 1. bdiff sync 首跑（自动建镜像+装hook，零LLM调用）")
    rc = cmd_sync(quiet=True, client=MockLLM({}), repo=REPO)
    print("   rc =", rc)

    print("== 2. 改代码：matchByName 增加纯空格拦截（未提交，hook场景即提交前）")
    m = REPO / "src/main/java/com/ad/attribution/Matcher.java"
    m.write_text(m.read_text().replace(
        "if (name == null || name.isEmpty()) {",
        "if (name == null || name.trim().isEmpty()) {",
    ))

    print("== 3. bdiff sync（影子：只讲被变更触碰的文件，1次LLM调用）")
    rc = cmd_sync(client=MockLLM({"文件: src/main/java/com/ad/attribution/Matcher.java": STORY_V3}), repo=REPO)
    print("   rc =", rc)

    print("== 4. 提交代码 v3（--no-verify 跳过hook：影子已在step3生成，避免demo再调真实API）")
    git("-c", "user.email=d@d", "-c", "user.name=d", "commit", "-am", "v3: matchByName 拦截纯空格姓名", "--no-verify")

    print("\n== 5. bdiff status")
    cmd_status(repo=REPO)

    print("\n== 6. bdiff diff（白话diff，这就是人要审的东西）")
    cmd_diff(repo=REPO)


if __name__ == "__main__":
    main()
