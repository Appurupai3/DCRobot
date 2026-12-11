"""Rules shared by the game panels and the single-player lobby."""

from collections.abc import Callable

import discord

from Multiplayer.games import BATTLE_GAME_RULES, BATTLE_GAMES


SOLO_RULES = {
    "骰子決鬥": "雙方各擲兩顆骰子。點數較高者獲勝，以點數差 × 0.5 計算收益或額外損失，平手退回本金。12 點對 2 點時，勝方獲 50 倍獎勵，敗方追加 10 倍懲罰。",
    "海盜寶藏": "依故事提示猜英文單字，每次選一個字母。猜出單字可收回本金和獎金，猜錯 6 次則落水並被追加扣款。猜錯越少，獎金越高。",
    "打氣球": "每次打氣都會提高可領倍率，同時有爆炸風險。可隨時按「結束打氣」領取獎金；爆炸會失去本金並抽取最多 10 倍醫藥費。成功打氣 11 次自動領取 500 倍獎金。",
    "賽馬競速": "下注時選擇 1～3 號馬。選中的馬率先衝線就能贏取該場獎金，落敗可取回本金的 20%。",
    "解謎挑戰": "在 8 次內猜出 4 位不重複的數字。A 代表數字和位置都正確，B 代表數字正確但位置錯誤。越早猜中，獎勵倍率越高。",
    "拋硬幣挑戰": "玩家和 AI 各選一組三枚正反面。AI 先選時隨機決定組合；玩家先選時，AI 把玩家第 2 枚反轉，再接玩家第 1、2 枚。系統連續投擲硬幣，最先連續出現的組合獲勝。玩家勝利可領取 3 倍下注。",
    "數字搜尋者": "推理三個位置的數字與顏色。可購買數字、顏色或隨機線索，確認答案後再提交猜測。倍率會同步調整費用與獎金。",
    "數字搜尋者2": "利用線索推理答案，通關可開放更高難度。N0～N15 逐步加入圖形線索、雜訊、額外規格、負面詞條與蝕刻章。各難度的費用與機制可從難度選單的詳細指南查看。",
    "特戰棋盤": (
        "在 15×13 棋盤選擇 3 個一次性技能對抗 3 名 AI。擊敗所有敵人，或在指定區域下包後守住 10 回合即可獲勝。"
        "超過 20 回合未下包或爆能器被拆除即失敗。\n\n"
        "⬜ 地面 · ⬛ 掩體 · 🟦 玩家 · 🟥 敵人 · 💠 爆能器 · ☁️ 煙霧 · ❄️ 緩速"
    ),
}
SOLO_RULES["海盜寶藏2"] = SOLO_RULES["海盜寶藏"]


class GameRulesButton(discord.ui.Button):
    def __init__(self, game: str, *, multiplayer: bool = False, row: int | None = None):
        super().__init__(label="規則說明", emoji="📖", style=discord.ButtonStyle.secondary, row=row)
        self.game = game
        self.multiplayer = multiplayer

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.multiplayer:
            info = BATTLE_GAMES[self.game]
            name = info["name"]
            rules = BATTLE_GAME_RULES.get(self.game, info["desc"])
            rules += "\n\n加入時扣除下注；開局前取消會退回下注。"
        else:
            name = self.game
            rules = SOLO_RULES[name]
        embed = discord.Embed(title=f"📖 {name} · 規則", description=rules, color=discord.Color.blurple())
        await interaction.response.send_message(embed=embed, ephemeral=True)


class GameStartView(discord.ui.View):
    def __init__(self, game: str, modal_factory: Callable[[], discord.ui.Modal]):
        super().__init__(timeout=180)
        self.modal_factory = modal_factory
        self.add_item(GameRulesButton(game))

    @discord.ui.button(label="設定下注", style=discord.ButtonStyle.primary)
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(self.modal_factory())


async def show_game_start(
    interaction: discord.Interaction, game: str, modal_factory: Callable[[], discord.ui.Modal],
    *, emoji: str = "🎮",
) -> None:
    await interaction.response.send_message(
        embed=discord.Embed(title=f"{emoji} {game}", color=discord.Color.blurple()),
        view=GameStartView(game, modal_factory),
        ephemeral=True,
    )
