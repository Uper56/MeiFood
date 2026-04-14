# 🥗 MeiFood: Dual-Engine AI Nutrition Analyzer

**MeiFood** is an intelligent nutrition tool designed to bridge the gap between "precise meal prepping" and "vague takeout estimations." Built with **Python** and **Streamlit**, it leverages **Gemini 2.5 Flash** to provide transparent, "white-box" nutritional insights.

---

## 🌟 Key Features

* **Dual-Mode Strategy**: 
    * **Pro Kitchen**: A strict mode for meal preppers. AI only calculates explicitly provided ingredients with zero hidden extras.
    * **Takeout Ease**: A "Hidden-Calorie-Aware" mode. AI automatically estimates oils, sugars, and sauces based on standard Chinese restaurant recipes.
* **Smart Override Hierarchy**: Implements strict logic: *Custom Notes > Cooking Tags > Mode Defaults*. User-specified grams always override AI inference.
* **Human-in-the-Loop (HITL)**: Users can manually fine-tune AI-estimated macros before final logging, ensuring 100% data accuracy.
* **White-Box Logic**: Displays the AI's step-by-step calculation logic for every dish, building user trust through transparency.

## 🛠️ Tech Stack

* **Frontend**: Streamlit
* **AI Engine**: Google Gemini 2.5 Flash (Structured Outputs)
* **Logic**: Python (Rule-based engine + LLM Inference)
* **Deployment**: Streamlit Community Cloud

---

## 🚀 Quick Start (Local)

1. Clone the repo.
2. Install dependencies: `pip install -r requirements.txt`
3. Set up your API Key in `.streamlit/secrets.toml`.
4. Run the app: `streamlit run app.py`

---
*Developed as an MVP to demonstrate AI Product Management & Engineering capabilities.*