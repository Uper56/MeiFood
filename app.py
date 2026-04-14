"""MeiFood — Streamlit 前端入口
UI + session_state 管理 + F1 单餐分析 + F2 全天汇总 + F3 目标建议。

核心护城河：
1. 所有跨刷新状态在页面顶部统一初始化，任何 UI 交互都不得清空 history。
2. 模式切换绑定 st.session_state["mode"]，仅改 Prompt 策略，不动历史数据。
3. 侧边栏最底部放 Mock Mode 开关（key=use_mock），值透传给 analyze_dish。
"""
from __future__ import annotations

import streamlit as st

from core_logic import (
    COOKING_TAG_LABELS,
    aggregate_macros,
    analyze_dish,
)

# =========================================================
# Page config（必须在任何 st.* 调用之前）
# =========================================================
st.set_page_config(
    page_title="MeiFood · AI 营养分析",
    page_icon="🥗",
    layout="wide",
    initial_sidebar_state="expanded",
)

# =========================================================
# Session State 护城河 —— 统一初始化，严禁其他地方重置 history
# =========================================================
_DEFAULTS: dict = {
    "history": [],                # list[dict]：全天进食记录
    "mode": "pro_kitchen",        # 当前模式
    "cooking_tag": "light",       # 当前烹饪标签
    "user_text_input": "",        # 主输入框
    "custom_note_input": "",      # 自定义备注
    "goal": "健康饮食",             # 减脂 / 增肌 / 健康饮食
    "target_calories": 2000,      # 每日热量目标
    "manual_macros": False,       # 是否手动配置三大营养素
    "target_protein_g": 100,      # 手动模式下的蛋白质目标
    "target_fat_g": 65,           # 手动模式下的脂肪目标
    "target_carbs_g": 250,        # 手动模式下的碳水目标
    "use_mock": False,            # Debug / 演示模式（置于 sidebar 顶部）
    "last_result": None,          # 最近一次分析结果
    "error_msg": None,            # 最近一次错误信息
}
for _k, _v in _DEFAULTS.items():
    if _k not in st.session_state:
        st.session_state[_k] = _v


# =========================================================
# 小工具
# =========================================================
def macro_targets() -> dict:
    """热量目标拆三大宏量营养素。manual_macros 开启时直接使用用户手动输入，关闭时按 goal 比例推算。

    换算：蛋白 4kcal/g，脂肪 9kcal/g，碳水 4kcal/g。
    """
    cal = st.session_state["target_calories"]

    # 极客手动模式：优先级最高，完全绕过比例计算
    if st.session_state.get("manual_macros"):
        return {
            "calories": cal,
            "protein_g": st.session_state["target_protein_g"],
            "fat_g": st.session_state["target_fat_g"],
            "carbs_g": st.session_state["target_carbs_g"],
        }

    goal = st.session_state["goal"]
    if goal == "减脂":
        p_ratio, f_ratio, c_ratio = 0.35, 0.25, 0.40
    elif goal == "增肌":
        p_ratio, f_ratio, c_ratio = 0.30, 0.20, 0.50
    else:
        p_ratio, f_ratio, c_ratio = 0.20, 0.30, 0.50
    return {
        "calories": cal,
        "protein_g": round(cal * p_ratio / 4),
        "fat_g": round(cal * f_ratio / 9),
        "carbs_g": round(cal * c_ratio / 4),
    }


def confidence_line(conf: str) -> str:
    color = {"high": "green", "medium": "orange", "low": "red"}.get(conf, "gray")
    label = {"high": "高", "medium": "中", "low": "低"}.get(conf, conf)
    return f":{color}[● 可信度 {label}（{conf}）]"


def render_progress(label: str, current: float, target: float, unit: str) -> None:
    if target <= 0:
        return
    pct = current / target
    pct_int = int(round(pct * 100))
    if pct >= 1.2:
        tail = f":red[（{pct_int}%）⚠️ 严重超标]"
    elif pct >= 1.0:
        tail = f":orange[（{pct_int}%）⚠️ 接近/刚过上限]"
    else:
        tail = f":blue[（{pct_int}%）]"
    st.progress(min(pct, 1.0))
    st.markdown(
        f"**{label}** &nbsp; {current:.0f} / {target:.0f} {unit} &nbsp; {tail}",
        unsafe_allow_html=False,
    )


# =========================================================
# Sidebar —— 按钮一律用 on_click 回调，避免 st.rerun() 与 widget 注册时序打架
# =========================================================
def _set_target_calories(val: int) -> None:
    st.session_state["target_calories"] = val


def _clear_history() -> None:
    st.session_state["history"] = []
    st.session_state["last_result"] = None


def render_sidebar() -> None:
    with st.sidebar:
        # Mock 开关置顶：最早进入 widget 注册表，状态在任何交互重绘中优先锁定
        st.checkbox("开启演示模式 (离线 Mock Data)", key="use_mock")
        st.divider()

        st.markdown("## 🎯 每日目标")

        # 预设：男 2000 / 女 1600（on_click 回调修改 session_state，无需显式 rerun）
        st.caption("快捷预设")
        c1, c2 = st.columns(2)
        c1.button(
            "男 2000",
            use_container_width=True,
            on_click=_set_target_calories,
            args=(2000,),
        )
        c2.button(
            "女 1600",
            use_container_width=True,
            on_click=_set_target_calories,
            args=(1600,),
        )

        st.number_input(
            "每日热量目标 (kcal)",
            min_value=800,
            max_value=5000,
            step=50,
            key="target_calories",
        )
        st.radio("饮食目标", ["减脂", "增肌", "健康饮食"], key="goal")

        # 手动配置三大营养素（碳循环 / 特定蛋白摄入量场景）
        st.toggle(
            "手动配置三大营养素（极客模式）",
            key="manual_macros",
            help="开启后，直接输入蛋白/脂肪/碳水的目标克数，绕过基于饮食目标的比例推算。",
        )
        if st.session_state["manual_macros"]:
            st.number_input(
                "蛋白质目标 (g)",
                min_value=0,
                max_value=500,
                step=5,
                key="target_protein_g",
            )
            st.number_input(
                "脂肪目标 (g)",
                min_value=0,
                max_value=300,
                step=5,
                key="target_fat_g",
            )
            st.number_input(
                "碳水目标 (g)",
                min_value=0,
                max_value=800,
                step=5,
                key="target_carbs_g",
            )
            st.caption(
                f":gray[手动值总热量 ≈ "
                f"{st.session_state['target_protein_g'] * 4 + st.session_state['target_fat_g'] * 9 + st.session_state['target_carbs_g'] * 4:.0f} "
                "kcal，供参考]"
            )

        st.divider()
        st.markdown(f"**今日已记录：** {len(st.session_state['history'])} 道菜")
        st.button(
            "🗑 清空全天记录",
            use_container_width=True,
            on_click=_clear_history,
        )


# =========================================================
# 单餐结果卡片 —— Human-in-the-loop：四大数字可编辑，提交时覆盖 AI 原值
# =========================================================
_EDIT_KEYS = ("edit_cal", "edit_p", "edit_f", "edit_c")


def _clear_edit_state() -> None:
    """清理单餐编辑框的 session_state，避免上一餐的编辑值污染下一餐。"""
    for k in _EDIT_KEYS:
        st.session_state.pop(k, None)


def _add_result_to_history() -> None:
    """把编辑后的数值覆盖到 result 上，再入 history。一旦手动改，calories 范围退化为单值。"""
    result = st.session_state.get("last_result")
    if result is None:
        return
    cal_mid = (result["calories_min"] + result["calories_max"]) / 2
    final_result = dict(result)
    edited_cal = st.session_state.get("edit_cal", cal_mid)
    final_result["calories_min"] = edited_cal
    final_result["calories_max"] = edited_cal  # 手动确认后取消范围，用确切值
    final_result["protein_g"] = st.session_state.get("edit_p", result["protein_g"])
    final_result["fat_g"] = st.session_state.get("edit_f", result["fat_g"])
    final_result["carbs_g"] = st.session_state.get("edit_c", result["carbs_g"])
    # 留痕：标记此条被用户校准过，方便后续审计 / UI 打标
    final_result["user_edited"] = any(k in st.session_state for k in _EDIT_KEYS)
    st.session_state["history"].append(final_result)
    st.session_state["last_result"] = None
    _clear_edit_state()


def _delete_history_item(idx: int) -> None:
    history = st.session_state["history"]
    if 0 <= idx < len(history):
        history.pop(idx)


def render_result_card(result: dict) -> None:
    st.subheader(result["dish_name"])
    st.caption("✨ AI 估算难免有偏差。加入汇总前，你可以直接改下面四个数字——比如 AI 给生米加了油，你把脂肪改成 0。")

    cal_mid = int(round((result["calories_min"] + result["calories_max"]) / 2))
    cal_ai_label = f"AI 估算范围：{result['calories_min']:.0f}–{result['calories_max']:.0f} kcal"

    c1, c2, c3, c4 = st.columns(4)
    c1.number_input(
        "热量 (kcal)",
        min_value=0,
        value=cal_mid,
        step=10,
        key="edit_cal",
        help=cal_ai_label,
    )
    c2.number_input(
        "蛋白质 (g)",
        min_value=0.0,
        value=float(result["protein_g"]),
        step=1.0,
        key="edit_p",
    )
    c3.number_input(
        "脂肪 (g)",
        min_value=0.0,
        value=float(result["fat_g"]),
        step=1.0,
        key="edit_f",
    )
    c4.number_input(
        "碳水 (g)",
        min_value=0.0,
        value=float(result["carbs_g"]),
        step=1.0,
        key="edit_c",
    )

    col_l, col_r = st.columns([1, 1])
    col_l.markdown(confidence_line(result["confidence"]))
    col_r.markdown(f":gray[钠：{result['sodium_mg']:.0f} mg]")

    with st.expander("🔍 查看 AI 计算逻辑 (白盒化)", expanded=False):
        st.markdown(f"**计算说明：** {result['calculation_logic']}")
        st.markdown("**食材明细（可据此判断该删哪项）：**")
        for ing in result["ingredients"]:
            is_user = ing["source"] == "user_input"
            src_label = "用户输入" if is_user else "AI 推算"
            src_color = "green" if is_user else "orange"
            st.markdown(
                f"- {ing['name']} — {ing['grams']:.0f} g "
                f":{src_color}[（{src_label}）]"
            )

    st.caption("仅供参考，不替代专业营养师建议")

    st.button(
        "➕ 确认无误，加入今日汇总",
        type="primary",
        key="add_to_history_btn",
        on_click=_add_result_to_history,
    )


# =========================================================
# 全天汇总 + 目标建议
# =========================================================
def render_history_and_summary() -> None:
    history = st.session_state["history"]
    if not history:
        st.info("今日尚未记录任何菜品。完成分析后点击「➕ 加入今日汇总」即可累加。")
        return

    st.markdown("### 今日已记录")
    for i, item in enumerate(history):
        col_a, col_b = st.columns([6, 1])
        cal_mid = (item["calories_min"] + item["calories_max"]) / 2
        col_a.markdown(
            f"{i + 1}. **{item['dish_name']}** &nbsp; "
            f":gray[{cal_mid:.0f} kcal · P {item['protein_g']:.1f}g · "
            f"F {item['fat_g']:.1f}g · C {item['carbs_g']:.1f}g]"
        )
        col_b.button(
            "删除",
            key=f"del_{i}",
            on_click=_delete_history_item,
            args=(i,),
        )

    totals = aggregate_macros(history)
    targets = macro_targets()

    st.markdown("### 全天汇总 vs 目标")
    render_progress("热量", totals["calories"], targets["calories"], "kcal")
    render_progress("蛋白质", totals["protein_g"], targets["protein_g"], "g")
    render_progress("脂肪", totals["fat_g"], targets["fat_g"], "g")
    render_progress("碳水", totals["carbs_g"], targets["carbs_g"], "g")

    if totals["calories"] >= targets["calories"] * 1.2:
        over = totals["calories"] - targets["calories"]
        st.error(
            f"⚠️ 热量已达目标 {int(totals['calories'] / targets['calories'] * 100)}%，"
            f"超出 {over:.0f} kcal。建议停止摄入或选择低卡替代。"
        )
    elif totals["calories"] >= targets["calories"]:
        st.warning(f"⚠️ 热量接近/刚过上限（{int(totals['calories'] / targets['calories'] * 100)}%），注意其余时段的摄入。")

    render_goal_advice(totals, targets)


def render_goal_advice(totals: dict, targets: dict) -> None:
    """F3：目标导向饮食建议（规则引擎，避免额外 API 调用开销）。"""
    st.markdown("### 目标建议")
    goal = st.session_state["goal"]

    protein_gap = targets["protein_g"] - totals["protein_g"]
    calorie_gap = targets["calories"] - totals["calories"]
    over_fat = totals["fat_g"] > targets["fat_g"]
    over_cal = totals["calories"] > targets["calories"]

    c_rec, c_avoid, c_note = st.columns(3)

    with c_rec:
        st.markdown("**推荐菜品**")
        recs: list[str] = []
        if protein_gap > 15:
            recs.append("高蛋白：鸡胸、牛里脊、水煮虾、豆腐、鸡蛋")
        if calorie_gap > 300 and goal != "减脂":
            recs.append("低卡饱腹：糙米饭、燕麦、水煮蔬菜")
        if goal == "增肌" and protein_gap > 0:
            recs.append("蛋白补充：蛋白粉、希腊酸奶、鸡胸三明治")
        if goal == "减脂" and calorie_gap > 0:
            recs.append("低密度：白灼菜、清蒸鱼、西兰花")
        if not recs:
            recs.append("当前摄入基本达标，无需额外补充。")
        st.markdown("\n".join(f"- {r}" for r in recs))

    with c_avoid:
        st.markdown("**避免菜品**")
        avoids: list[str] = []
        if over_cal:
            avoids.append("油炸类（炸鸡、薯条、天妇罗）")
            avoids.append("浓汁勾芡（宫保鸡丁、糖醋排骨）")
        if over_fat:
            avoids.append("高脂零食（薯片、奶油蛋糕）")
        if goal == "减脂":
            avoids.append("含糖饮料（奶茶、果汁）")
        if not avoids:
            avoids.append("暂无需特别规避。")
        st.markdown("\n".join(f"- {a}" for a in avoids))

    with c_note:
        st.markdown("**今日补充建议**")
        notes: list[str] = []
        if protein_gap > 15:
            notes.append(f"蛋白质还差 {protein_gap:.0f}g 未达标，建议安排一餐高蛋白。")
        if calorie_gap > 0 and not over_cal:
            notes.append(f"还剩 {calorie_gap:.0f} kcal 预算。")
        if over_cal:
            notes.append(
                f"热量已超 {totals['calories'] - targets['calories']:.0f} kcal，"
                "其余时段以蔬菜/水为主。"
            )
        if totals.get("sodium_mg", 0) > 2000:
            notes.append("钠摄入偏高（>2000mg），减少酱料与腌制品。")
        if not notes:
            notes.append("今日节奏良好，继续保持。")
        st.markdown("\n".join(f"- {n}" for n in notes))


# =========================================================
# 主页面
# =========================================================
def render_main() -> None:
    st.title("🥗 MeiFood")
    st.caption("双场景 AI 营养分析引擎 · Pro Kitchen · Takeout Ease")

    # 模式切换（注意：只改 Prompt 策略，不动 history）
    st.radio(
        "**选择模式**",
        options=["pro_kitchen", "takeout_ease"],
        format_func=lambda x: (
            "🍳 Pro Kitchen（精准备餐 · AI 不加料）"
            if x == "pro_kitchen"
            else "🛵 Takeout Ease（外卖估算 · AI 主动补全）"
        ),
        horizontal=True,
        key="mode",
    )

    # 输入 + 分析
    with st.form("analysis_form", clear_on_submit=False):
        if st.session_state["mode"] == "pro_kitchen":
            placeholder = "例：200g生鸡胸肉 + 200g包菜"
            help_text = "Pro Kitchen 建议写明生重与克数，AI 只算你说的那些。"
        else:
            placeholder = "例：黄焖鸡腿饭 / 麻辣香锅"
            help_text = "Takeout Ease 下 AI 会主动补全底油、糖、勾芡等隐藏热量。"

        st.text_area(
            "食材 / 菜名",
            placeholder=placeholder,
            help=help_text,
            height=80,
            key="user_text_input",
        )
        st.radio(
            "烹饪方式（三选一）",
            options=["strict", "light", "normal"],
            format_func=lambda x: COOKING_TAG_LABELS[x],
            horizontal=True,
            key="cooking_tag",
        )
        st.text_input(
            "自定义备注（可选 · 最高优先级，可覆盖标签与模式默认）",
            placeholder='如"只喷了3g橄榄油，完全没放糖"',
            key="custom_note_input",
        )
        submitted = st.form_submit_button(
            "✨ 开始分析",
            type="primary",
            use_container_width=True,
        )

    if submitted:
        user_text = st.session_state["user_text_input"].strip()
        if not user_text:
            st.warning("请先输入食材或菜名。")
        else:
            with st.spinner("AI 正在分析…"):
                try:
                    result = analyze_dish(
                        user_text=user_text,
                        mode=st.session_state["mode"],
                        cooking_tag=st.session_state["cooking_tag"],
                        custom_note=st.session_state["custom_note_input"].strip() or None,
                        mock=st.session_state["use_mock"],
                    )
                    st.session_state["last_result"] = result
                    st.session_state["error_msg"] = None
                    # 清空上一餐的微调编辑值，让 number_input 用新 result 的 value= 初始化
                    _clear_edit_state()
                except Exception as e:
                    st.session_state["last_result"] = None
                    st.session_state["error_msg"] = f"{type(e).__name__}: {e}"

    if st.session_state["error_msg"]:
        st.error(
            f"分析失败：{st.session_state['error_msg']}\n\n"
            "若反复失败，可在左侧侧栏底部开启「演示模式 (离线 Mock Data)」跑完整流程。"
        )

    if st.session_state["last_result"]:
        st.divider()
        render_result_card(st.session_state["last_result"])

    st.divider()
    render_history_and_summary()


# =========================================================
# Entry
# =========================================================
render_sidebar()
render_main()
