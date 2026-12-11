from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ui import Button, View, Modal, TextInput
from typing import Callable, Optional
import random
import re
from dcrbot.battle import BATTLE_GAMES, prepare_battle_lobby
from dcrbot.achievements import AchievementView, format_achievement_unlock_text, unlock_new_achievement_records
from dcrbot.game_rules import GameRulesButton, SOLO_RULES, show_game_start
from dcrbot.bank import BankGuiView, build_bank_gui_payload, move_wallet_to_bank
from dcrbot.birthfire import launch_birthfire, render_firework_frame, run_birthfire_animation
from dcrbot.multiplayer import (
    BattleLobbyView,
    MultiBattleMenu,
    build_battle_embed,
    build_multiplayer_lobby_embed,
    configure_multiplayer_bot,
    launch_battle_lobby,
)
from dcrbot.portfolio import (
    PortfolioStatsView,
    build_game_records_embed,
    build_portfolio_embeds,
)
from dcrbot.data_heist import CoinFlipChallengeModal
from dcrbot.pirate_game import PirateTreasure2Modal, PirateTreasureModal
from dcrbot.puzzle import PuzzleBetModal
from dcrbot.runtime import create_discord_bot, load_discord_token, patch_discord_test_stubs
from dcrbot.solo_games import BalloonPumpModal, HorseRaceModal, resolve_dice_duel
from dcrbot.turing_machine import NumberSearcher2DifficultyView, NumberSearcherView, build_number_searcher2_difficulty_embed
from dcrbot.valorant import ValorantSkillSelectView, build_valorant_intro_embed
from dcrbot.storage import (
    append_game_record,
    load_data,
    open_account,
    save_data,
)


patch_discord_test_stubs()
bot = create_discord_bot()
configure_multiplayer_bot(bot)




# ===========================
# === 資料存取區 ===
# ===========================
# 移至 dcrbot.storage 模組

# ===========================
# === UI 組件定義區 ===
# ===========================

class PayModal(Modal, title='💸 轉帳中心'):
    recipient_id = TextInput(label='對方 User ID', placeholder='右鍵複製 ID', required=True, min_length=15)
    amount_input = TextInput(label='金額', placeholder='整數', required=True)

    async def on_submit(self, interaction: discord.Interaction):
        await open_account(interaction.user)
        users = load_data()
        sender = str(interaction.user.id)
        target = self.recipient_id.value
        try:
            amt = int(self.amount_input.value)
            if amt <= 0 or sender == target:
                raise ValueError
            if users[sender]["wallet"] < amt:
                await interaction.response.send_message("❌ 餘額不足。", ephemeral=True)
                return
            
            receiver = await bot.fetch_user(int(target))
            await open_account(receiver)
            
            users[sender]["wallet"] -= amt
            users[str(receiver.id)]["wallet"] += amt
            save_data(users)
            await interaction.response.send_message(f"✅ 已轉帳 ${amt} 給 {receiver.mention}", ephemeral=True)
        except Exception:
            await interaction.response.send_message("❌ 轉帳失敗，請檢查 ID 或金額。", ephemeral=True)


class SimplePostGameView(View):
    def __init__(self, user: discord.User, replay_handler: Callable[[discord.Interaction], object], menu_builder: Callable | None = None, *, game_name: str):
        super().__init__(timeout=180)
        self.author_id = user.id
        self.replay_handler = replay_handler
        self.menu_builder = menu_builder
        if game_name in SOLO_RULES:
            self.add_item(GameRulesButton(game_name, row=0))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("❌ 這不是你的遊戲結算面板！", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="再來一次", style=discord.ButtonStyle.primary, emoji="🔁", row=0)
    async def replay(self, interaction: discord.Interaction, button: Button):
        await self.replay_handler(interaction)
        self.stop()

    @discord.ui.button(label="返回主畫面", style=discord.ButtonStyle.secondary, emoji="🎮", row=0)
    async def return_to_main(self, interaction: discord.Interaction, button: Button):
        if self.menu_builder is None:
            await interaction.response.send_message("❌ 目前無法返回主畫面，請重新使用 /opengame。", ephemeral=True)
            return

        menu_payload = self.menu_builder(interaction.user)
        await interaction.response.edit_message(
            content=None,
            embed=menu_payload.get("embed"),
            view=menu_payload.get("view"),
        )
        self.stop()


class EconomyMenu(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="工作", style=discord.ButtonStyle.blurple, emoji="🔨", row=0, custom_id="economy_work")
    async def work_btn(self, interaction: discord.Interaction, button: Button):
        await open_account(interaction.user)
        users = load_data()
        earnings = random.randrange(10, 500)
        users[str(interaction.user.id)]["wallet"] += earnings
        amt = load_data()[str(interaction.user.id)]["wallet"]
        save_data(users)
        await interaction.response.send_message(f"🔨 賺了 ${earnings} 💰 目前錢包: ${amt+earnings}", ephemeral=True)

    @discord.ui.button(label="餘額", style=discord.ButtonStyle.green, emoji="💰", row=0, custom_id="economy_balance")
    async def bal_btn(self, interaction: discord.Interaction, button: Button):
        await open_account(interaction.user)
        account = load_data()[str(interaction.user.id)]
        wallet = int(account.get("wallet", 0) or 0)
        bank = int(account.get("bank", 0) or 0)
        await interaction.response.send_message(f"💰 錢包: ${wallet:,}｜🏦 銀行: ${bank:,}", ephemeral=True)

    @discord.ui.button(label="銀行", style=discord.ButtonStyle.green, emoji="🏦", row=0, custom_id="economy_bank_gui")
    async def bank_gui_btn(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(**await build_bank_gui_payload(interaction.user))
        
    @discord.ui.button(label="轉帳", style=discord.ButtonStyle.green, emoji="💸", row=0, custom_id="economy_pay")
    async def pay_btn(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_modal(PayModal())

    @discord.ui.button(label="開啟單人遊戲", style=discord.ButtonStyle.red, emoji="🎮", row=1, custom_id="economy_solo")
    async def open_game_btn(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(**build_game_menu(interaction.user))

    @discord.ui.button(label="多人遊戲", style=discord.ButtonStyle.danger, emoji="⚔️", row=1, custom_id="economy_multiplayer")
    async def open_battle(self, interaction: discord.Interaction, button: Button):
        embed = build_multiplayer_lobby_embed()
        await interaction.response.send_message(embed=embed, view=MultiBattleMenu())

    @discord.ui.button(label="排行榜", style=discord.ButtonStyle.secondary, emoji="🏅", row=3, custom_id="economy_ranking")
    async def ranking_btn(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(**build_ranking_message())

    @discord.ui.button(label="遊戲紀錄", style=discord.ButtonStyle.secondary, emoji="📜", row=3, custom_id="economy_game_records")
    async def game_records_btn(self, interaction: discord.Interaction, button: Button):
        await open_account(interaction.user)
        await interaction.response.send_message(embed=build_game_records_embed(interaction.user), ephemeral=True)

    @discord.ui.button(label="Portfolio", style=discord.ButtonStyle.secondary, emoji="📊", row=3, custom_id="economy_portfolio")
    async def portfolio_btn(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer(thinking=True)
        await open_account(interaction.user)
        embeds, files = build_portfolio_embeds(interaction.user)
        await interaction.followup.send(embeds=embeds, files=files, view=PortfolioStatsView(interaction.user))

    @discord.ui.button(label="成就收藏", style=discord.ButtonStyle.secondary, emoji="🏆", row=4, custom_id="economy_achievement")
    async def achievement_btn(self, interaction: discord.Interaction, button: Button):
        await open_account(interaction.user)
        view = AchievementView(interaction.user)
        await interaction.response.send_message(embed=view.build_embed(), view=view, ephemeral=True)


async def resolve_basic_bet(
    interaction: discord.Interaction,
    user: discord.User,
    amount: int,
    *,
    game_name: str,
    reward_mult_range: tuple[float, float],
    penalty_chance: float,
    penalty_mult_range: tuple[float, float],
    crit_chance: float = 0.1,
) -> None:
    if interaction.user.id != user.id:
        await interaction.response.send_message("❌ 這不是你的遊戲結算面板！", ephemeral=True)
        return

    await open_account(user)
    users = load_data()
    uid = str(user.id)

    if users[uid]["wallet"] < amount:
        await interaction.response.send_message(f"❌ 錢包餘額不足，無法用 ${amount} 再來一次。", ephemeral=True)
        return

    users[uid]["wallet"] -= amount

    outcome = random.random()
    critical = False

    if outcome < penalty_chance:
        extra_loss = int(amount * random.uniform(*penalty_mult_range))
        users[uid]["wallet"] = max(0, users[uid]["wallet"] - extra_loss)
        net_delta = -amount - extra_loss
        record_result = "失敗"
        result_text = (
            f"😢 {game_name} 失利，扣除下注 ${amount}，另外被處罰 ${extra_loss}。\n"
            "（扣款已反映在錢包）"
        )
    else:
        reward_multiplier = random.uniform(*reward_mult_range)
        if random.random() < crit_chance:
            critical = True
            reward_multiplier *= 1.5

        reward = int(amount * reward_multiplier)
        users[uid]["wallet"] += amount + reward
        net_delta = reward
        record_result = "成功"
        crit_text = "（暴擊收益 x1.5！）" if critical else ""
        result_text = f"🎉 {game_name} 成功！返還下注 ${amount}，另獲得 ${reward}。{crit_text}"

    balance = users[uid]["wallet"]
    append_game_record(
        users,
        uid,
        game_name=game_name,
        result=record_result,
        bet=amount,
        delta=net_delta,
        balance=balance,
        details=result_text,
    )
    save_data(users)
    achievement_text = format_achievement_unlock_text(unlock_new_achievement_records(uid, game_name))

    async def replay_handler(replay_interaction: discord.Interaction) -> None:
        await resolve_basic_bet(
            replay_interaction,
            user,
            amount,
            game_name=game_name,
            reward_mult_range=reward_mult_range,
            penalty_chance=penalty_chance,
            penalty_mult_range=penalty_mult_range,
            crit_chance=crit_chance,
        )

    post_view = SimplePostGameView(user, replay_handler, build_game_menu, game_name=game_name)
    final_text = f"{result_text}\n目前錢包餘額：${balance}"
    if achievement_text:
        final_text += f"\n\n{achievement_text}"
    await interaction.response.send_message(
        final_text,
        view=post_view,
        ephemeral=True,
    )


async def process_basic_bet(interaction: discord.Interaction, modal: BetModal):
    if interaction.user.id != modal.user.id:
        await interaction.response.send_message("❌ 這不是你的下注視窗！請自行開啟遊戲。", ephemeral=True)
        return

    try:
        amount = int(modal.bet_amount.value)
    except ValueError:
        await interaction.response.send_message("❌ 下注金額必須是正整數。", ephemeral=True)
        return

    if amount < 10:
        await interaction.response.send_message("❌ 下注金額至少需要 10 金幣。", ephemeral=True)
        return

    await resolve_basic_bet(
        interaction,
        modal.user,
        amount,
        game_name=modal.game_name,
        reward_mult_range=modal.reward_mult_range,
        penalty_chance=modal.penalty_chance,
        penalty_mult_range=modal.penalty_mult_range,
        crit_chance=modal.crit_chance,
    )


async def resolve_custom_bet(
    interaction: discord.Interaction,
    user: discord.User,
    amount: int,
    *,
    game_name: str,
    resolve_func: Callable[[int, str], tuple[str, int, list[str]]],
    public_result: bool = False,
) -> None:
    if interaction.user.id != user.id:
        await interaction.response.send_message("❌ 這不是你的遊戲結算面板！", ephemeral=True)
        return

    await open_account(user)
    users = load_data()
    uid = str(user.id)

    if users[uid]["wallet"] < amount:
        await interaction.response.send_message(f"❌ 錢包餘額不足，無法用 ${amount} 再來一次。", ephemeral=True)
        return

    users[uid]["wallet"] -= amount

    result_text, payout_change, frames = resolve_func(amount, uid)
    users[uid]["wallet"] = max(0, users[uid]["wallet"] + payout_change)
    balance = users[uid]["wallet"]
    extra_stats = {}
    if game_name == "骰子決鬥":
        totals = [int(value) for value in re.findall(r"=(\d+)", result_text)]
        player_total, enemy_total = (totals + [0, 0])[:2]
        diff = player_total - enemy_total
        special_win = player_total == 12 and enemy_total == 2
        special_loss = player_total == 2 and enemy_total == 12
        extra_stats = {
            "cashout_total": max(0, payout_change),
            "cashout_count": 1 if payout_change > 0 else 0,
            "crit_50x_count": 1 if special_win else 0,
            "dice_diff_1_win": 1 if diff == 1 else 0,
            "dice_diff_10_win": 1 if diff >= 10 else 0,
            "dice_big_win": 1 if diff > 5 else 0,
            "dice_big_loss": 1 if diff < -5 else 0,
            "special_20_win_count": 1 if special_win else 0,
            "special_20_loss_count": 1 if special_loss else 0,
            "special_20_reward_multiplier": 50 if special_win else 0,
            "dice_first_big_win": 1 if diff > 3 else 0,
            "dice_close_game": 1 if abs(diff) <= 2 else 0,
            "dice_near_10x_penalty": 1 if enemy_total == 12 and player_total == 3 else 0,
            "dice_total_12_count": (1 if player_total == 12 else 0) + (1 if enemy_total == 12 else 0),
            "dice_total_2_count": (1 if player_total == 2 else 0) + (1 if enemy_total == 2 else 0),
            "dice_half_step_profit": 1 if diff > 0 else 0,
            "dice_win_streak_5": 1 if diff > 0 else 0,
            "dice_loss_streak_6_big": 1 if diff < -4 else 0,
            "dice_roll_count": 4,
        }
    append_game_record(
        users,
        uid,
        game_name=game_name,
        result="完成",
        bet=amount,
        delta=payout_change - amount,
        balance=balance,
        details=result_text,
        extra_stats=extra_stats,
    )
    save_data(users)
    achievement_text = format_achievement_unlock_text(unlock_new_achievement_records(uid, game_name))

    async def replay_handler(replay_interaction: discord.Interaction) -> None:
        await resolve_custom_bet(
            replay_interaction,
            user,
            amount,
            game_name=game_name,
            resolve_func=resolve_func,
            public_result=public_result,
        )

    response_ephemeral = not public_result
    if frames:
        await interaction.response.defer(ephemeral=response_ephemeral)
        progress = await interaction.followup.send(frames[0], ephemeral=response_ephemeral)
        for frame in frames[1:]:
            await asyncio.sleep(1.1)
            await progress.edit(content=frame)

        final_text = f"{result_text}\n目前錢包餘額：${balance}"
        if achievement_text:
            final_text += f"\n\n{achievement_text}"
        post_view = SimplePostGameView(user, replay_handler, build_game_menu, game_name=game_name)
        await asyncio.sleep(1.1)
        await progress.edit(content=final_text, view=post_view)
    else:
        post_view = SimplePostGameView(user, replay_handler, build_game_menu, game_name=game_name)
        final_text = f"{result_text}\n目前錢包餘額：${balance}"
        if achievement_text:
            final_text += f"\n\n{achievement_text}"
        await interaction.response.send_message(
            final_text,
            view=post_view,
            ephemeral=response_ephemeral,
        )


async def process_custom_bet(interaction: discord.Interaction, modal: CustomBetModal):
    if interaction.user.id != modal.user.id:
        await interaction.response.send_message("❌ 這不是你的下注視窗！請自行開啟遊戲。", ephemeral=True)
        return

    try:
        amount = int(modal.bet_amount.value)
    except ValueError:
        await interaction.response.send_message("❌ 下注金額必須是正整數。", ephemeral=True)
        return

    if amount < 10:
        await interaction.response.send_message("❌ 下注金額至少需要 10 金幣。", ephemeral=True)
        return

    await resolve_custom_bet(
        interaction,
        modal.user,
        amount,
        game_name=modal.game_name,
        resolve_func=modal.resolve_func,
        public_result=modal.public_result,
    )


class BetModal(Modal):
    def __init__(
        self,
        user: discord.User,
        game_name: str,
        reward_mult_range: tuple[float, float],
        penalty_chance: float,
        penalty_mult_range: tuple[float, float],
        crit_chance: float = 0.1,
    ):
        super().__init__(title=f"💰 {game_name} - 請輸入下注金額")
        self.user = user
        self.game_name = game_name
        self.reward_mult_range = reward_mult_range
        self.penalty_chance = penalty_chance
        self.penalty_mult_range = penalty_mult_range
        self.crit_chance = crit_chance

        self.bet_amount = TextInput(label="下注金額", placeholder="至少 10 金幣，需為正整數", required=True)
        self.add_item(self.bet_amount)

    async def on_submit(self, interaction: discord.Interaction):
        await process_basic_bet(interaction, self)


class CustomBetModal(Modal):
    def __init__(
        self,
        user: discord.User,
        game_name: str,
        resolve_func: Callable[[int, str], tuple[str, int, list[str]]],
        *,
        public_result: bool = False,
    ):
        super().__init__(title=f"💰 {game_name} - 請輸入下注金額")
        self.user = user
        self.game_name = game_name
        self.resolve_func = resolve_func
        self.public_result = public_result
        self.bet_amount = TextInput(label="下注金額", placeholder="至少 10 金幣，需為正整數", required=True)
        self.add_item(self.bet_amount)

    async def on_submit(self, interaction: discord.Interaction):
        await process_custom_bet(interaction, self)



class GameMenu(View):
    def __init__(self, user: discord.User):
        super().__init__(timeout=180)
        self.author_id = user.id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("❌ 這不是你的遊戲面板！請自行使用 /opengame 開啟。", ephemeral=True)
            return False
        return True

    async def start_game(
        self,
        interaction: discord.Interaction,
        *,
        game_name: str,
        reward_mult_range: tuple[float, float],
        penalty_chance: float,
        penalty_mult_range: tuple[float, float],
        crit_chance: float = 0.1,
    ):
        await interaction.response.send_modal(
            BetModal(
                interaction.user,
                game_name,
                reward_mult_range,
                penalty_chance,
                penalty_mult_range,
                crit_chance,
            )
        )

    async def start_custom_game(
        self,
        interaction: discord.Interaction,
        *,
        game_name: str,
        resolve_func: Callable[[int, str], tuple[str, int, list[str]]],
        public_result: bool = False,
    ):
        await show_game_start(
            interaction, game_name, lambda: CustomBetModal(
                interaction.user,
                game_name,
                resolve_func,
                public_result=public_result,
            ),
            emoji="🎲",
        )

    @discord.ui.button(label="骰子決鬥", style=discord.ButtonStyle.primary, emoji="🎲", row=0)
    async def dice_duel(self, interaction: discord.Interaction, button: Button):
        await self.start_custom_game(
            interaction,
            game_name="骰子決鬥",
            resolve_func=resolve_dice_duel,
            public_result=True,
        )

    @discord.ui.button(label="海盜寶藏", style=discord.ButtonStyle.success, emoji="🏴\u200d☠️", row=0)
    async def pirate_treasure(self, interaction: discord.Interaction, button: Button):
        await show_game_start(interaction, "海盜寶藏", lambda: PirateTreasureModal(interaction.user, build_game_menu), emoji="🏴‍☠️")

    @discord.ui.button(label="海盜寶藏2", style=discord.ButtonStyle.danger, emoji="🗺️", row=0)
    async def pirate_treasure2(self, interaction: discord.Interaction, button: Button):
        await show_game_start(interaction, "海盜寶藏2", lambda: PirateTreasure2Modal(interaction.user, build_game_menu), emoji="🗺️")

    @discord.ui.button(label="打氣球", style=discord.ButtonStyle.danger, emoji="🎈", row=0)
    async def balloon_pump(self, interaction: discord.Interaction, button: Button):
        await show_game_start(interaction, "打氣球", lambda: BalloonPumpModal(interaction.user, build_game_menu), emoji="🎈")

    @discord.ui.button(label="賽馬競速", style=discord.ButtonStyle.primary, emoji="🐎", row=1)
    async def horse_race(self, interaction: discord.Interaction, button: Button):
        await show_game_start(interaction, "賽馬競速", lambda: HorseRaceModal(interaction.user, build_game_menu), emoji="🐎")

    @discord.ui.button(label="解謎挑戰", style=discord.ButtonStyle.success, emoji="🧩", row=1)
    async def puzzle_trial(self, interaction: discord.Interaction, button: Button):
        await show_game_start(interaction, "解謎挑戰", lambda: PuzzleBetModal(interaction.user, build_game_menu), emoji="🧩")

    @discord.ui.button(label="拋硬幣挑戰", style=discord.ButtonStyle.danger, emoji="🪙", row=1)
    async def coin_flip_challenge(self, interaction: discord.Interaction, button: Button):
        await show_game_start(interaction, "拋硬幣挑戰", lambda: CoinFlipChallengeModal(interaction.user, build_game_menu), emoji="🪙")

    @discord.ui.button(label="數字搜尋者", style=discord.ButtonStyle.primary, emoji="🔢", row=2)
    async def number_searcher(self, interaction: discord.Interaction, button: Button):
        view = NumberSearcherView(interaction.user, build_game_menu)
        embed, file = view.build_embed_and_file("選擇倍率，開始搜尋。")
        await interaction.response.send_message(embed=embed, file=file, view=view)
        view.message = await interaction.original_response()

    @discord.ui.button(label="數字搜尋者2", style=discord.ButtonStyle.success, emoji="🔢", row=2)
    async def number_searcher2(self, interaction: discord.Interaction, button: Button):
        await open_account(interaction.user)
        await interaction.response.send_message(
            embed=build_number_searcher2_difficulty_embed(interaction.user),
            view=NumberSearcher2DifficultyView(interaction.user, build_game_menu),
        )

    @discord.ui.button(label="特戰棋盤", style=discord.ButtonStyle.danger, emoji="🎯", row=2)
    async def valorant_tactics(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(
            embed=build_valorant_intro_embed(),
            view=ValorantSkillSelectView(interaction.user, build_game_menu),
        )

    @discord.ui.button(label="遊戲說明", style=discord.ButtonStyle.secondary, emoji="ℹ️", row=3)
    async def game_help(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(embed=build_game_help_embed(), ephemeral=True)

    @discord.ui.button(label="遊戲紀錄", style=discord.ButtonStyle.secondary, emoji="📜", row=3)
    async def game_records(self, interaction: discord.Interaction, button: Button):
        await open_account(interaction.user)
        await interaction.response.send_message(embed=build_game_records_embed(interaction.user), ephemeral=True)

    @discord.ui.button(label="Portfolio", style=discord.ButtonStyle.secondary, emoji="📊", row=3)
    async def portfolio(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer(thinking=True)
        await open_account(interaction.user)
        embeds, files = build_portfolio_embeds(interaction.user)
        await interaction.followup.send(embeds=embeds, files=files, view=PortfolioStatsView(interaction.user))

    @discord.ui.button(label="成就收藏", style=discord.ButtonStyle.secondary, emoji="🏆", row=4)
    async def achievement(self, interaction: discord.Interaction, button: Button):
        await open_account(interaction.user)
        view = AchievementView(interaction.user)
        await interaction.response.send_message(embed=view.build_embed(), view=view, ephemeral=True)


def build_game_menu(user: discord.User):
    embed = discord.Embed(
        title="🎮 單人遊戲", description="選擇遊戲。", color=discord.Color.blurple(),
    )
    return {"embed": embed, "view": GameMenu(user), "ephemeral": False}


def build_game_help_embed() -> discord.Embed:
    embed = discord.Embed(title="📖 單人遊戲規則", color=discord.Color.blurple())
    for name, rules in SOLO_RULES.items():
        embed.add_field(name=name, value=rules, inline=False)
    return embed


async def send_deferred_payload(
    interaction: discord.Interaction,
    payload_or_factory: dict | Callable[[], dict],
    *,
    ephemeral: bool | None = None,
) -> None:
    """Acknowledge slash commands before building and sending menu/embed payloads."""

    defer_ephemeral = ephemeral
    if defer_ephemeral is None and isinstance(payload_or_factory, dict):
        defer_ephemeral = bool(payload_or_factory.get("ephemeral", False))
    defer_ephemeral = bool(defer_ephemeral)

    try:
        if not interaction.response.is_done():
            await interaction.response.defer(thinking=True, ephemeral=defer_ephemeral)
    except discord.NotFound:
        return

    payload = payload_or_factory() if callable(payload_or_factory) else payload_or_factory
    send_kwargs = dict(payload)
    send_ephemeral = bool(send_kwargs.pop("ephemeral", defer_ephemeral))
    await interaction.followup.send(**send_kwargs, ephemeral=send_ephemeral)


def build_economy_menu() -> dict:
    embed = discord.Embed(
        title="🎮 經濟遊戲 & 銀行系統",
        description="點擊按鈕或使用指令操作",
        color=discord.Color.dark_red(),
    )
    embed.add_field(
        name="快速指令",
        value=(
            "`/openmenu` 開啟選單\n"
            "`/opengame` 開啟單人遊戲\n"
            "`/battle` 建立多人遊戲\n"
            "`/bank`, `/bankgui` 開啟銀行\n"
            "`/ranking` 查看排行榜\n"
            "`/portfolio` 查看個人資訊與遊戲營利"
        ),
        inline=False,
    )
    return {"embed": embed, "view": EconomyMenu(), "ephemeral": False}


def build_ranking_message(limit: int = 10):
    users = load_data()
    if not users:
        return {"content": "目前沒有經濟資料，快去玩遊戲賺錢吧！", "ephemeral": True}

    sorted_users = sorted(users.items(), key=lambda item: item[1].get("wallet", 0), reverse=True)
    lines = []
    for idx, (user_id, data) in enumerate(sorted_users[:limit], start=1):
        wallet = data.get("wallet", 0)
        lines.append(f"#{idx} - <@{user_id}>：${wallet}")

    embed = discord.Embed(title="🏅 經濟排行榜", description="透過遊戲與工作累積你的財富！", color=discord.Color.blue())
    embed.add_field(name="Top 成員", value="\n".join(lines), inline=False)
    return {"embed": embed, "ephemeral": True}

# ===========================
# === 指令區 ===
# ===========================

@bot.event
async def on_ready():
    try:
        await bot.tree.sync()
    except Exception as e:
        print(f"Slash command sync failed: {e}")
    # Register persistent menus so any posted lobbies remain clickable for everyone
    bot.add_view(EconomyMenu())
    bot.add_view(MultiBattleMenu())
    print(f'已登入：{bot.user}')




@bot.tree.command(name="battle", description="建立下注戰局並邀請玩家加入")
@app_commands.describe(amount="每位玩家的下注金額；留空則開啟多人遊戲選單")
@app_commands.choices(
    game=[app_commands.Choice(name=info["name"], value=key) for key, info in BATTLE_GAMES.items()]
)
async def battle_command(
    interaction: discord.Interaction,
    amount: int | None = None,
    game: app_commands.Choice[str] | None = None,
):
    if amount is None and game is None:
        await interaction.response.send_message(embed=build_multiplayer_lobby_embed(), view=MultiBattleMenu())
        return
    if amount is None or game is None:
        await interaction.response.send_message("❌ 請同時提供每人下注金額與遊戲，或直接使用 `/battle` 開啟多人遊戲選單。", ephemeral=True)
        return

    await launch_battle_lobby(interaction, amount, game.value)


@bot.command(name="battle")
async def battle_prefix(ctx, amount: int = None, *, game: str = None):
    if amount is None or game is None:
        await ctx.send(
            "❌ 請提供下注金額與遊戲代碼，例如：`!battle 100 rps`\n"
            "可用遊戲：" + ", ".join(f"`{key}`" for key in BATTLE_GAMES.keys())
        )
        return

    match, error_message = await prepare_battle_lobby(ctx.author, amount, game)
    if error_message:
        await ctx.send(error_message)
        return

    view = BattleLobbyView(match.id)
    sent = await ctx.send(
        embed=build_battle_embed(match, "等待玩家加入，贏家全拿！"), view=view
    )
    match.message = sent
@bot.command(name="甩門")
async def slam_door(ctx):  
    member = ctx.author.mention
    await ctx.send(f'{member}你好可怕喔')

@bot.tree.command(name="甩門", description="可怕")
async def slam_door(interaction: discord.Interaction):
    member = interaction.user.mention 
    await interaction.response.send_message(f'{member}你好可怕喔')

@bot.tree.command(name="opengame", description="開啟單人遊戲 GUI")
async def opengame_command(interaction: discord.Interaction):
    await send_deferred_payload(interaction, lambda: build_game_menu(interaction.user), ephemeral=False)


@bot.tree.command(name="openmenu", description="開啟經濟選單")
async def openmenu_command(interaction: discord.Interaction):
    await send_deferred_payload(interaction, build_economy_menu, ephemeral=False)


@bot.tree.command(name="birthfire", description="為壽星播放 30 秒生日煙火")
@app_commands.describe(name="壽星名稱，預設為你的暱稱")
async def birthfire_command(interaction: discord.Interaction, name: str | None = None):
    await launch_birthfire(interaction.response.send_message, interaction.original_response, name or "", interaction.user)


@bot.tree.command(name="ranking", description="展示經濟排行榜")
async def ranking_command(interaction: discord.Interaction):
    await send_deferred_payload(interaction, build_ranking_message, ephemeral=True)


@bot.tree.command(name="bank", description="開啟 Bank GUI，或直接把錢包金幣存進銀行")
@app_commands.describe(amount="可選：要存入的金額；輸入 all 可存入全部錢包餘額")
async def bank_command(interaction: discord.Interaction, amount: str | None = None):
    if amount is None:
        await interaction.response.send_message(**await build_bank_gui_payload(interaction.user))
        return

    embed, error = await move_wallet_to_bank(interaction.user, amount)
    if error:
        await interaction.response.send_message(error, ephemeral=True)
        return
    await interaction.response.send_message(embed=embed, view=BankGuiView(interaction.user), ephemeral=True)


@bot.tree.command(name="bankgui", description="開啟可存錢與取錢的 Bank GUI")
async def bankgui_command(interaction: discord.Interaction):
    await interaction.response.send_message(**await build_bank_gui_payload(interaction.user))


@bot.tree.command(name="portfolio", description="查看個人資訊與遊戲營利紀錄")
@app_commands.describe(user="要查看的使用者；留空則查看自己")
async def portfolio_command(interaction: discord.Interaction, user: discord.User | None = None):
    target = user or interaction.user
    await interaction.response.defer(thinking=True, ephemeral=False)
    await open_account(target)
    embeds, files = build_portfolio_embeds(target)
    await interaction.followup.send(embeds=embeds, files=files, view=PortfolioStatsView(target, interaction.user), ephemeral=False)


@bot.tree.command(name="rankgame", description="快速查看經濟排行榜")
async def rankgame_command(interaction: discord.Interaction):
    await send_deferred_payload(interaction, build_ranking_message, ephemeral=True)


@bot.command(name="portfolio")
async def portfolio_prefix(ctx, user: Optional[discord.User] = None):
    target = user or ctx.author
    await open_account(target)
    embeds, files = build_portfolio_embeds(target)
    await ctx.send(embeds=embeds, files=files, view=PortfolioStatsView(target, ctx.author))


@bot.command(name="bank")
async def bank_prefix(ctx, amount: str = None):
    if amount is None:
        payload = await build_bank_gui_payload(ctx.author)
        await ctx.send(embed=payload["embed"], view=payload["view"])
        return

    embed, error = await move_wallet_to_bank(ctx.author, amount)
    if error:
        await ctx.send(error)
        return
    await ctx.send(embed=embed, view=BankGuiView(ctx.author))


@bot.command(name="bankgui")
async def bankgui_prefix(ctx):
    payload = await build_bank_gui_payload(ctx.author)
    await ctx.send(embed=payload["embed"], view=payload["view"])


@bot.command()
async def openmenu(ctx):
    payload = build_economy_menu()
    await ctx.send(embed=payload["embed"], view=payload["view"])


@bot.command(name="birthfire")
async def birthfire_prefix(ctx, *, name: str = None):
    display_name = name or ctx.author.display_name
    message = await ctx.send(embed=render_firework_frame(display_name, 30))
    asyncio.create_task(run_birthfire_animation(message, display_name))


def main() -> None:
    token = load_discord_token()
    if token:
        bot.run(token)
    else:
        print("請先前往.env輸入你的DCToken")


if __name__ == "__main__":
    main()
