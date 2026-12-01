"""開發端公鑰（Ed25519，base64）與撤銷清單網址。由 tools/license_tool.py 寫入，門市端不可修改。

PUBLIC_KEY_B64 空字串：尚未設定 → 系統視為「無有效授權」並進入唯讀模式。
REVOCATION_URL 空字串：不做線上撤銷檢查（只靠授權到期）。
"""
PUBLIC_KEY_B64 = "YVvTm9JDitxl2pLOFUac7cwX3FqZ0QAGGVPEFYU7wUc="
REVOCATION_URL = "https://allencreeperqq.github.io/dreamon-license/revocation.txt"
