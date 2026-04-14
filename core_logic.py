"""MeiFood 核心逻辑：Gemini API 调用、Prompt 构建、结构化 JSON 解析、Mock 数据、全天汇总。

设计原则（见 CLAUDE_CODE_PROMPT.md / PRD v3.0）：
- 双模式架构：Pro Kitchen 不加料 / Takeout Ease 主动补全
- Prompt Override 优先级：自定义备注 > 烹饪标签 > 模式默认值
- 结构化输出：使用 Gemini 原生 response_schema 强制锁定 JSON
- Mock Mode：预置数据与真实 API 同 Schema，保证离线可演示
"""
from __future__ import annotations

import copy
import json
import os
from typing import Literal, Optional

import google.generativeai as genai

# =========================================================
# 1. 响应 Schema（与 PRD §3.2.5 / CLAUDE_CODE_PROMPT.md 完全一致）
# =========================================================
RESPONSE_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "dish_name": {"type": "string", "description": "菜名/食材描述"},
        "ingredients": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "grams": {"type": "number"},
                    "source": {
                        "type": "string",
                        "enum": ["user_input", "ai_estimated"],
                    },
                },
                "required": ["name", "grams", "source"],
            },
        },
        "calories_min": {"type": "number", "description": "热量下限 kcal"},
        "calories_max": {"type": "number", "description": "热量上限 kcal"},
        "protein_g": {"type": "number"},
        "fat_g": {"type": "number"},
        "carbs_g": {"type": "number"},
        "sodium_mg": {"type": "number"},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "calculation_logic": {"type": "string", "description": "极简计算过程说明"},
        "mode": {"type": "string", "enum": ["pro_kitchen", "takeout_ease"]},
    },
    "required": [
        "dish_name",
        "ingredients",
        "calories_min",
        "calories_max",
        "protein_g",
        "fat_g",
        "carbs_g",
        "sodium_mg",
        "confidence",
        "calculation_logic",
        "mode",
    ],
}

REQUIRED_FIELDS: list[str] = RESPONSE_SCHEMA["required"]

Mode = Literal["pro_kitchen", "takeout_ease"]
CookingTag = Literal["strict", "light", "normal"]

COOKING_TAG_LABELS: dict[str, str] = {
    "strict": "严格减脂 / 水煮 / 空气炸",
    "light": "健康少油 / 轻煎烤",
    "normal": "正常家常 / 外卖重油",
}

COOKING_TAG_RULES: dict[str, str] = {
    "strict": "【烹饪约束】仅计算食材本体，零额外油脂、零调料热量。",
    "light": "【烹饪约束】仅额外计入约 5g 基础烹饪油（~45kcal），不追加其他隐藏调料。",
    "normal": "【烹饪约束】按传统家常/外卖标准，主动补全底油、糖分、勾芡、酱料等隐藏配料热量。",
}

# =========================================================
# 2. 双模式 System Prompt
# =========================================================
SYSTEM_PROMPT_PRO = """你是一个严格的营养计算器（Pro Kitchen 精准备餐模式）。
铁律：
1. 只计算用户明确提供的食材；用户没有提到的调料、油脂、配菜，一律不得计入。
2. 热量参考 USDA/主流营养数据库共识值；对同一食材尽量给稳定输出；confidence 默认 high。
3. 如果用户在"自定义备注"中提供了任何具体克数（如"3g橄榄油"），立刻放弃所有默认推算，对该项做绝对值加法（3g 橄榄油 ≈ 27kcal），不得忽略。
4. 烹饪标签是对"AI 是否可以补充油脂"的授权强度约束；优先级低于自定义备注，高于模式默认值。
5. ingredients 条目必须标注 source：用户明确写出的 = user_input；确需你补充的极少数项 = ai_estimated（Pro Kitchen 下尽量避免补充）。
6. calculation_logic 用极简一句话说明：谁提供多少克、各自多少热量，便于用户核对。
7. 严格按 response_schema 输出 JSON，不要多余字段、不要 markdown、不要解释性前后缀。"""

SYSTEM_PROMPT_EASE = """你是一位资深中餐营养师（Takeout Ease 外卖估算模式）。
铁律：
1. 用户通常只给菜名；你需要基于中餐标准菜谱主动补全：主料、配菜、底油、糖、勾芡、酱料等"热量刺客"。
2. 返回合理估算范围（calories_min/max），不要假装精确；典型外卖同菜不同店差异 20–40% 属正常。
3. confidence 默认 medium；菜名非常模糊或做法差异极大（如"炒饭""家常菜"）给 low。
4. 如果用户备注里给了具体克数（如"多加了3g橄榄油"），必须按绝对值加法叠加，不得忽略。
5. ingredients：用户明确提到的 source=user_input；你推断补全的 source=ai_estimated。
6. calculation_logic：一段话说清"按标准份量估算 + 关键隐藏配料的量级"，让用户知道你补了哪些。
7. 严格按 response_schema 输出 JSON，不要多余字段、不要 markdown、不要解释性前后缀。"""


# =========================================================
# 3. Key 管理：st.secrets 优先（本地 & 云端一致），CLI 回退 env
# =========================================================
def get_api_key() -> str:
    """优先 st.secrets（.streamlit/secrets.toml 或 Streamlit Cloud），CLI 回退 GEMINI_API_KEY 环境变量。"""
    try:
        import streamlit as st  # 延迟导入，CLI 场景也能走到这里
        try:
            return st.secrets["GEMINI_API_KEY"]
        except Exception:
            pass
    except Exception:
        pass

    key = os.environ.get("GEMINI_API_KEY")
    if key:
        return key

    raise RuntimeError(
        "未找到 GEMINI_API_KEY。请在 .streamlit/secrets.toml 中写入 "
        'GEMINI_API_KEY = "..."，或设置环境变量 GEMINI_API_KEY。'
    )


# =========================================================
# 4. Prompt 构建（Override 优先级：备注 > 标签 > 模式默认）
# =========================================================
def build_user_prompt(
    mode: Mode,
    user_text: str,
    cooking_tag: CookingTag,
    custom_note: Optional[str] = None,
) -> str:
    mode_label = "Pro Kitchen（精准备餐）" if mode == "pro_kitchen" else "Takeout Ease（外卖估算）"
    tag_label = COOKING_TAG_LABELS[cooking_tag]
    tag_rule = COOKING_TAG_RULES[cooking_tag]

    if custom_note and custom_note.strip():
        note_section = (
            "【用户自定义备注（最高优先级：若含具体克数必须做绝对值加法，覆盖一切默认推算）】\n"
            f"{custom_note.strip()}"
        )
    else:
        note_section = "【用户自定义备注】（无）"

    return (
        f"【模式】{mode_label}\n"
        f"【用户输入】{user_text}\n"
        f"【烹饪标签】{tag_label}\n"
        f"{tag_rule}\n"
        f"{note_section}\n\n"
        "请严格遵循 Prompt Override 优先级：自定义备注 > 烹饪标签 > 模式默认值，"
        "并返回符合 response_schema 的 JSON。"
    )


# =========================================================
# 5. 主入口：analyze_dish
# =========================================================
def analyze_dish(
    user_text: str,
    mode: Mode = "pro_kitchen",
    cooking_tag: CookingTag = "light",
    custom_note: Optional[str] = None,
    mock: bool = False,
    model_name: str = "gemini-2.5-flash",
) -> dict:
    """单餐营养分析。mock=True 时返回离线预置数据，结构与真实 API 完全一致。"""
    if mock:
        return get_mock(user_text, mode)

    if not user_text or not user_text.strip():
        raise ValueError("user_text 为空。")

    genai.configure(api_key=get_api_key())
    system_prompt = SYSTEM_PROMPT_PRO if mode == "pro_kitchen" else SYSTEM_PROMPT_EASE
    user_prompt = build_user_prompt(mode, user_text, cooking_tag, custom_note)

    model = genai.GenerativeModel(
        model_name=model_name,
        system_instruction=system_prompt,
    )
    response = model.generate_content(
        user_prompt,
        generation_config={
            "response_mime_type": "application/json",
            "response_schema": RESPONSE_SCHEMA,
            "temperature": 0.2,
        },
    )
    data = json.loads(response.text)
    # 兜底：强制回填 mode，避免模型偶发错填
    data["mode"] = mode
    return data


# =========================================================
# 6. Mock 数据（≥3 组，Schema 与真实 API 完全同构）
# =========================================================
MOCK_DATA: dict[tuple[str, str], dict] = {
    ("pro_kitchen", "chicken_cabbage"): {
        "dish_name": "200g生鸡胸肉 + 200g包菜（水煮/严格减脂）",
        "ingredients": [
            {"name": "生鸡胸肉", "grams": 200, "source": "user_input"},
            {"name": "包菜", "grams": 200, "source": "user_input"},
        ],
        "calories_min": 240,
        "calories_max": 260,
        "protein_g": 47,
        "fat_g": 3.5,
        "carbs_g": 11,
        "sodium_mg": 120,
        "confidence": "high",
        "calculation_logic": "200g生鸡胸提供蛋白质约46g、热量约220kcal；200g包菜约30kcal。严格减脂标签下未计入任何油脂或调料。",
        "mode": "pro_kitchen",
    },
    ("takeout_ease", "yellow_braised_chicken"): {
        "dish_name": "黄焖鸡腿饭（外卖标准份）",
        "ingredients": [
            {"name": "鸡腿肉（带皮）", "grams": 180, "source": "ai_estimated"},
            {"name": "米饭", "grams": 280, "source": "ai_estimated"},
            {"name": "土豆/青椒/香菇配菜", "grams": 120, "source": "ai_estimated"},
            {"name": "烹饪油", "grams": 18, "source": "ai_estimated"},
            {"name": "生抽/豆瓣酱等酱料", "grams": 15, "source": "ai_estimated"},
        ],
        "calories_min": 680,
        "calories_max": 820,
        "protein_g": 38,
        "fat_g": 28,
        "carbs_g": 82,
        "sodium_mg": 1650,
        "confidence": "medium",
        "calculation_logic": "按外卖标准份量估算：鸡腿肉约180g（带皮脂肪偏高）、米饭约280g、配菜约120g；隐含烹饪油约18g、酱料约15g。常规做法下热量 680–820kcal，钠偏高。",
        "mode": "takeout_ease",
    },
    ("takeout_ease", "malatang"): {
        "dish_name": "麻辣香锅（标准份量）",
        "ingredients": [
            {"name": "综合食材（肉片+蔬菜+豆制品）", "grams": 450, "source": "ai_estimated"},
            {"name": "红油/烹饪油", "grams": 30, "source": "ai_estimated"},
            {"name": "花椒/辣椒/香料", "grams": 10, "source": "ai_estimated"},
            {"name": "糖 + 酱料", "grams": 18, "source": "ai_estimated"},
        ],
        "calories_min": 780,
        "calories_max": 980,
        "protein_g": 32,
        "fat_g": 58,
        "carbs_g": 45,
        "sodium_mg": 2100,
        "confidence": "medium",
        "calculation_logic": "麻辣香锅以红油重炒为典型做法：食材约450g，隐含红油约30g（约270kcal）、糖+酱料18g；脂肪与钠都是热量刺客，估算 780–980kcal。",
        "mode": "takeout_ease",
    },
}


def get_mock(user_text: str, mode: Mode) -> dict:
    """按关键词匹配 mock；未命中时给默认样本，保证 UI 流程永远不断。"""
    text = user_text or ""
    if mode == "pro_kitchen":
        return copy.deepcopy(MOCK_DATA[("pro_kitchen", "chicken_cabbage")])
    if "黄焖" in text:
        return copy.deepcopy(MOCK_DATA[("takeout_ease", "yellow_braised_chicken")])
    if "麻辣" in text or "香锅" in text:
        return copy.deepcopy(MOCK_DATA[("takeout_ease", "malatang")])
    return copy.deepcopy(MOCK_DATA[("takeout_ease", "yellow_braised_chicken")])


# =========================================================
# 7. F2 全天汇总
# =========================================================
def aggregate_macros(entries: list[dict]) -> dict:
    """把 session 内多条 analyze 结果累加；热量取 (min+max)/2。"""
    if not entries:
        return {
            "calories": 0.0,
            "protein_g": 0.0,
            "fat_g": 0.0,
            "carbs_g": 0.0,
            "sodium_mg": 0.0,
            "count": 0,
        }
    calories = sum((e["calories_min"] + e["calories_max"]) / 2 for e in entries)
    return {
        "calories": round(calories, 1),
        "protein_g": round(sum(e["protein_g"] for e in entries), 1),
        "fat_g": round(sum(e["fat_g"] for e in entries), 1),
        "carbs_g": round(sum(e["carbs_g"] for e in entries), 1),
        "sodium_mg": round(sum(e["sodium_mg"] for e in entries), 1),
        "count": len(entries),
    }


# =========================================================
# 8. CLI 测试块：python core_logic.py 真实 API；加 --mock 离线
# =========================================================
if __name__ == "__main__":
    import io
    import sys

    # Windows 终端默认 gbk，强制 utf-8 输出中文
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", line_buffering=True)

    cases = [
        {
            "label": "T1 | Pro Kitchen + 严格减脂 | 200g生鸡胸肉+200g包菜",
            "args": {
                "user_text": "200g生鸡胸肉+200g包菜",
                "mode": "pro_kitchen",
                "cooking_tag": "strict",
            },
            "expect": "仅计算鸡胸+包菜，零油脂，~250kcal，confidence=high",
        },
        {
            "label": "T2 | Pro Kitchen + 健康少油 | 200g生鸡胸做的宫保鸡丁",
            "args": {
                "user_text": "200g生鸡胸做的宫保鸡丁",
                "mode": "pro_kitchen",
                "cooking_tag": "light",
            },
            "expect": "鸡胸 + ~5g 烹饪油；不补花生/干辣椒等配料",
        },
        {
            "label": "T3 | Takeout Ease + 正常家常 | 宫保鸡丁",
            "args": {
                "user_text": "宫保鸡丁",
                "mode": "takeout_ease",
                "cooking_tag": "normal",
            },
            "expect": "自动补全花生/干辣椒/底油，~450-600kcal，confidence=medium",
        },
        {
            "label": "T4 | Pro Kitchen + 自定义备注覆盖 | 200g鸡胸+100g糙米 + 3g橄榄油",
            "args": {
                "user_text": "200g生鸡胸+100g糙米",
                "mode": "pro_kitchen",
                "cooking_tag": "normal",
                "custom_note": "只喷了3g橄榄油，完全没放糖",
            },
            "expect": "备注覆盖标签：只加 3g 油（~27kcal），不补全其他调料",
        },
    ]

    use_mock = "--mock" in sys.argv
    mode_tag = "MOCK" if use_mock else "REAL API"
    print(f"=== MeiFood core_logic CLI 测试（{mode_tag}）===\n")

    pass_count = 0
    for case in cases:
        print(f"[{case['label']}]")
        print(f"  期望：{case['expect']}")
        try:
            result = analyze_dish(**case["args"], mock=use_mock)
            missing = [k for k in REQUIRED_FIELDS if k not in result]
            print("  返回 JSON：")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if missing:
                print(f"  [FAIL] 缺字段：{missing}")
            else:
                pass_count += 1
                print(
                    f"  [OK] 11 字段齐；热量 {result['calories_min']}–{result['calories_max']} kcal；"
                    f"confidence={result['confidence']}；ingredients={len(result['ingredients'])} 项"
                )
        except Exception as e:
            print(f"  [FAIL] 异常：{type(e).__name__}: {e}")
        print()

    print(f"=== 单餐测试结果：{pass_count}/{len(cases)} 通过 ===\n")

    print("=== 汇总测试（aggregate_macros，使用 mock 数据组合）===")
    combo = [
        get_mock("200g生鸡胸肉+200g包菜", "pro_kitchen"),
        get_mock("黄焖鸡腿饭", "takeout_ease"),
        get_mock("麻辣香锅", "takeout_ease"),
    ]
    print(json.dumps(aggregate_macros(combo), ensure_ascii=False, indent=2))
