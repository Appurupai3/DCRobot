from __future__ import annotations

import asyncio
from copy import deepcopy
import logging
from typing import Optional

import discord
from discord.ui import Button, Modal, TextInput, View

from Multiplayer.blackjack import BlackjackBattleView
from Multiplayer.games import BATTLE_GAME_EMOJIS, GOMOKU_HOST_ORDERS, get_battle_game_max_players
from Multiplayer.gomoku import GomokuBattleView
from Multiplayer.greedy_dice import GreedyDiceBattleView
from Multiplayer.incan_gold_battle import IncanGoldBattleView
from Multiplayer.random_contest import resolve_random_contest
from Multiplayer.revolver_duel import RevolverDuelView
from Multiplayer.rps import RPSBattleView
from Multiplayer.shared import (
    build_battle_embed,
    configure_multiplayer_bot as configure_multiplayer_bot,
    distribute_winnings,
    finalize_battle,
    refund_contributions,
)
from dcrbot.battle import (
    BATTLE_GAMES, BattleMatch, active_battles, normalize_game_key,
    prepare_battle_lobby, prepare_battle_rematch,
)
from dcrbot.game_rules import GameRulesButton
from dcrbot.storage import load_data, open_account, save_data


logger = logging.getLogger(__name__)


async def launch_battle_lobby(interaction: discord.Interaction, amount: int, game_key: str) -> BattleMatch | None:
    match, error_message = await prepare_battle_lobby(interaction.user, amount, game_key)
    if error_message:
        if interaction.response.is_done():
            await interaction.followup.send(error_message, ephemeral=True)
        else:
            await interaction.response.send_message(error_message, ephemeral=True)
        return None

    view = BattleLobbyView(match.id)
    embed = build_battle_embed(match, "等待玩家加入")
    try:
        if interaction.response.is_done():
            match.message = await interaction.followup.send(embed=embed, view=view, wait=True)
        else:
            await interaction.response.send_message(embed=embed, view=view)
            match.message = await interaction.original_response()
    except discord.HTTPException:
        logger.exception("Could not publish battle lobby %s", match.id)
        refund_contributions(match)
        await finalize_battle(match, "開房失敗，已退回下注。", replay=False)
        return None
    return match


class BattleSetupModal(Modal):
    def __init__(self):
        super().__init__(title="⚔️ 建立戰局")
        self.bet_amount = TextInput(label="每人下注", placeholder="至少 10 金幣", required=True)
        self.game_choice = TextInput(
            label="遊戲", placeholder="rps / 21 點 / 貪婪骰 ...", required=True
        )
        self.add_item(self.bet_amount)
        self.add_item(self.game_choice)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            amount = int(self.bet_amount.value)
        except ValueError:
            await interaction.response.send_message("❌ 金額需為正整數。", ephemeral=True)
            return

        game_key = normalize_game_key(self.game_choice.value)
        if not game_key:
            valid = "、".join(info["name"] for info in BATTLE_GAMES.values())
            await interaction.response.send_message(
                f"❌ 找不到這個遊戲，請輸入：{valid}", ephemeral=True
            )
            return

        await launch_battle_lobby(interaction, amount, game_key)


class BattleBetModal(Modal):
    def __init__(self, game_key: str):
        game_name = BATTLE_GAMES.get(game_key, {}).get("name", "多人遊戲")
        super().__init__(title=f"⚔️ {game_name} - 設定下注")
        self.game_key = game_key
        self.bet_amount = TextInput(label="每人下注", placeholder="至少 10 金幣", required=True)
        self.add_item(self.bet_amount)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            amount = int(self.bet_amount.value)
        except ValueError:
            await interaction.response.send_message("❌ 金額需為正整數。", ephemeral=True)
            return

        await launch_battle_lobby(interaction, amount, self.game_key)


def format_battle_game_list() -> str:
    return "\n".join(f"• {info['name']}: {info['desc']}" for info in BATTLE_GAMES.values())


class GomokuOrderSelect(discord.ui.Select):
    def __init__(self, match: BattleMatch):
        self.match = match
        options = [
            discord.SelectOption(label=label, value=value, default=value == match.gomoku_host_order)
            for value, label in GOMOKU_HOST_ORDERS.items()
        ]
        super().__init__(placeholder="房主選擇先後手", options=options, row=1)

    async def callback(self, interaction: discord.Interaction) -> None:
        match = self.match
        if not match.active or match.started:
            await interaction.response.send_message("房間已關閉或已開局。", ephemeral=True)
            return
        if interaction.user.id != match.host_id:
            await interaction.response.send_message("只有房主可以選擇先後手。", ephemeral=True)
            return

        match.gomoku_host_order = self.values[0]
        for option in self.options:
            option.default = option.value == match.gomoku_host_order
        status = "等待玩家加入" if len(match.participants) < 2 else "等待房主開局"
        await interaction.response.edit_message(embed=build_battle_embed(match, status), view=self.view)


class BattleLobbyView(View):
    def __init__(self, match_id: int):
        super().__init__(timeout=3600)
        self.match_id = match_id
        match = active_battles[match_id]
        self.add_item(GameRulesButton(match.game_key, multiplayer=True))
        if match.game_key == "gomoku":
            self.add_item(GomokuOrderSelect(match))

    def get_match(self) -> Optional[BattleMatch]:
        return active_battles.get(self.match_id)

    async def on_timeout(self) -> None:
        match = self.get_match()
        if match and match.active and not match.started:
            refund_contributions(match)
            await finalize_battle(match, "戰局逾時，已退回下注。", replay=False)

    @discord.ui.button(label="加入戰局", style=discord.ButtonStyle.success, emoji="✅")
    async def join(self, interaction: discord.Interaction, button: Button):
        match = self.get_match()
        if not match or not match.active or match.started:
            await interaction.response.send_message("❌ 房間已停止接受加入。", ephemeral=True)
            return

        if interaction.user.id in match.participants:
            await interaction.response.send_message("⚠️ 你已加入戰局。", ephemeral=True)
            return

        max_players = get_battle_game_max_players(match.game_key)
        if len(match.participants) >= max_players:
            await interaction.response.send_message(f"⚠️ 這個房間上限為 {max_players} 人。", ephemeral=True)
            return

        await open_account(interaction.user)
        users = load_data()
        uid = str(interaction.user.id)
        if users[uid]["wallet"] < match.bet:
            await interaction.response.send_message("❌ 錢包不足以加入。", ephemeral=True)
            return

        users[uid]["wallet"] -= match.bet
        save_data(users)
        match.participants.append(interaction.user.id)
        match.pot += match.bet
        match.contributions[interaction.user.id] = match.bet

        embed = build_battle_embed(match, "已加入，等待開局者開始。")
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="開始戰局", style=discord.ButtonStyle.primary, emoji="🚀")
    async def start(self, interaction: discord.Interaction, button: Button):
        match = self.get_match()
        if not match or not match.active or match.started:
            await interaction.response.send_message("❌ 房間已關閉或已開局。", ephemeral=True)
            return

        if interaction.user.id != match.host_id:
            await interaction.response.send_message("❌ 只有開局者可以開始。", ephemeral=True)
            return

        max_players = get_battle_game_max_players(match.game_key)
        min_players = 2
        if len(match.participants) < min_players:
            await interaction.response.send_message("❌ 至少需要 2 位玩家。", ephemeral=True)
            return
        if len(match.participants) > max_players:
            await interaction.response.send_message(f"❌ 這個遊戲最多 {max_players} 人。", ephemeral=True)
            return

        match.started = True
        try:
            await interaction.response.edit_message(
                embed=build_battle_embed(match, "戰局進行中"), view=BattleRulesView(match.game_key)
            )
        except discord.HTTPException:
            match.started = False
            raise
        self.stop()
        await launch_started_battle(interaction, match)

    @discord.ui.button(label="取消戰局", style=discord.ButtonStyle.danger, emoji="🛑")
    async def cancel(self, interaction: discord.Interaction, button: Button):
        match = self.get_match()
        if not match or not match.active or match.started:
            await interaction.response.send_message("❌ 房間已關閉或已開局。", ephemeral=True)
            return

        if interaction.user.id != match.host_id:
            await interaction.response.send_message("❌ 只有開局者可以取消。", ephemeral=True)
            return

        refund_contributions(match)
        match.active = False
        active_battles.pop(match.id, None)
        embed = build_battle_embed(match, "已取消並退回所有下注。")
        await interaction.response.edit_message(embed=embed, view=BattleRulesView(match.game_key))
        self.stop()


class BattleRulesView(View):
    def __init__(self, game_key: str):
        super().__init__(timeout=3600)
        self.add_item(GameRulesButton(game_key, multiplayer=True))


class BattlePostGameView(View):
    def __init__(self, match: BattleMatch):
        super().__init__(timeout=180)
        self.match = match
        self.message: discord.Message | None = None
        self.result_embed: discord.Embed | None = None
        self.votes: set[int] = set()
        self.lock = asyncio.Lock()
        self.closed = False
        self.vote.label = f"繼續 0/{len(match.participants)}"
        self.add_item(GameRulesButton(match.game_key, multiplayer=True))

    def with_options(self, embed: discord.Embed) -> discord.Embed:
        self.result_embed = embed
        return deepcopy(embed).add_field(
            name=f"下一局 · 每人 ${self.match.bet:,}",
            value="繼續：全員同意後直接開局。\n再來一次：建立新房，等待玩家加入。",
            inline=False,
        )

    async def on_timeout(self) -> None:
        async with self.lock:
            self.closed = True
            await self.update_buttons()

    async def update_buttons(self) -> None:
        self.vote.disabled = self.replay.disabled = self.closed
        self.vote.label = f"繼續 {len(self.votes)}/{len(self.match.participants)}"
        if self.message:
            try:
                if self.closed:
                    await self.message.edit(embed=self.result_embed, view=BattleRulesView(self.match.game_key))
                else:
                    await self.message.edit(view=self)
            except discord.HTTPException:
                logger.warning("Could not update replay buttons for battle %s", self.match.id)

    @discord.ui.button(label="繼續", style=discord.ButtonStyle.primary, emoji="▶️")
    async def vote(self, interaction: discord.Interaction, button: Button) -> None:
        await self.choose(interaction, continue_game=True)

    @discord.ui.button(label="再來一次", style=discord.ButtonStyle.secondary, emoji="🔁")
    async def replay(self, interaction: discord.Interaction, button: Button) -> None:
        await self.choose(interaction, continue_game=False)

    async def choose(self, interaction: discord.Interaction, *, continue_game: bool) -> None:
        if interaction.user.id not in self.match.participants:
            await interaction.response.send_message("只有這局的玩家可以開下一局。", ephemeral=True)
            return
        await interaction.response.defer()
        async with self.lock:
            if self.closed:
                await interaction.followup.send("這場戰局的續局選項已關閉。", ephemeral=True)
                return
            if not continue_game:
                new_match = await launch_battle_lobby(interaction, self.match.bet, self.match.game_key)
                if new_match:
                    self.closed = True
                    await self.update_buttons()
                    self.stop()
                return

            self.votes.add(interaction.user.id)
            if self.votes != set(self.match.participants):
                await self.update_buttons()
                return
            match, missing = prepare_battle_rematch(self.match)
            if match is None:
                await self.update_buttons()
                names = "、".join(f"<@{uid}>" for uid in missing)
                await interaction.followup.send(
                    f"{names} 的錢包餘額不足。補足後可再按「繼續」。", ephemeral=True
                )
                return

            try:
                match.message = await interaction.followup.send(
                    embed=build_battle_embed(match, "全員已同意，戰局開始"),
                    view=BattleRulesView(match.game_key), wait=True,
                )
            except discord.HTTPException:
                logger.exception("Could not publish rematch room %s", match.id)
                refund_contributions(match)
                await finalize_battle(match, "開局失敗，已退回下注。", replay=False)
                await self.update_buttons()
                return

            if await launch_started_battle(interaction, match):
                self.closed = True
                await self.update_buttons()
                self.stop()


async def launch_started_battle(interaction: discord.Interaction, match: BattleMatch) -> bool:
    try:
        await start_battle(interaction, match)
    except Exception:
        logger.exception("Could not start battle %s", match.id)
        if match.active and match.game_message is None:
            refund_contributions(match)
            await finalize_battle(match, "開局失敗，已退回下注。", replay=False)
            return False
    return True


async def start_battle(interaction: discord.Interaction, match: BattleMatch) -> None:
    file = None
    if match.game_key == "rps":
        view = RPSBattleView(match)
        prompt = discord.Embed(title="✊ 剪刀石頭布", description="請出拳 · 40 秒", color=discord.Color.teal())
    elif match.game_key == "dice_duel":
        view = GreedyDiceBattleView(match)
        prompt = view.build_status_embed()
    elif match.game_key == "blackjack":
        view = BlackjackBattleView(match)
        await view.load_player_profiles(interaction.guild, interaction.client)
        prompt, file = view.build_status_embed(), view.render_table()
    elif match.game_key == "archery":
        view = RevolverDuelView(match)
        await view.setup_initial_items()
        prompt = view.build_status_embed()
    elif match.game_key == "gomoku":
        view = GomokuBattleView(match)
        await view.load_player_avatars()
        prompt, file = view.build_status_embed(), view.render_board_file()
    elif match.game_key == "chess":
        from Multiplayer.chess_battle import ChessBattleView

        view = ChessBattleView(match)
        prompt, file = view.build_status_embed(), view.render_board_file()
    elif match.game_key == "incan_gold":
        view = IncanGoldBattleView(match)
        await view.load_player_avatars()
        prompt, file = view.build_status_embed(), view.render_file()
    else:
        winners, detail_text = resolve_random_contest(match)
        payout_text = distribute_winnings(match, winners)
        match.active = False
        summary = discord.Embed(title=f"🎯 {BATTLE_GAMES[match.game_key]['name']} · 結果", color=discord.Color.blurple())
        summary.add_field(name="賽況", value=detail_text or "—", inline=False)
        summary.add_field(name="結算", value=payout_text, inline=False)
        try:
            result = await interaction.followup.send(embed=summary, wait=True)
        except discord.HTTPException:
            result = None
        await finalize_battle(match, payout_text, result_message=result, result_embed=summary)
        return

    if not isinstance(view, IncanGoldBattleView):
        view.add_item(GameRulesButton(match.game_key, multiplayer=True))
    try:
        if match.game_key in {"gomoku", "blackjack", "dice_duel", "chess"}:
            # Long games outlive the interaction token used for webhook messages.
            channel = interaction.channel
            if not isinstance(channel, discord.abc.Messageable):
                raise RuntimeError("No messageable channel for the game board")
            message = await channel.send(embed=prompt, file=file, view=view)
        elif file is None:
            message = await interaction.followup.send(embed=prompt, view=view, wait=True)
        else:
            message = await interaction.followup.send(embed=prompt, file=file, view=view, wait=True)
    except Exception:
        view.stop()
        if isinstance(view, GreedyDiceBattleView):
            view.cancel_round_timer()
        raise
    match.game_message = view.message = message
    if isinstance(view, RevolverDuelView):
        await view.begin_turn(view.current_player)


class MultiBattleMenu(View):
    def __init__(self):
        super().__init__(timeout=None)
        self._build_buttons()

    def _build_buttons(self):
        for idx, (key, info) in enumerate(BATTLE_GAMES.items()):
            button = Button(
                label=info.get("name", key),
                style=discord.ButtonStyle.secondary,
                emoji=BATTLE_GAME_EMOJIS[key],
                row=idx // 3,
                custom_id=f"battle_menu_{key}",
            )

            async def make_callback(interaction: discord.Interaction, game_key=key):
                await interaction.response.send_modal(BattleBetModal(game_key))

            button.callback = make_callback
            self.add_item(button)


def build_multiplayer_lobby_embed() -> discord.Embed:
    return discord.Embed(
        title="⚔️ 多人遊戲大廳",
        description="選擇遊戲，輸入每人下注金額。",
        color=discord.Color.dark_red(),
    )
