from __future__ import annotations

import asyncio
import random
import time

import discord
from discord.ui import Button, View

from dcrbot.battle import BattleMatch
from Multiplayer.games import format_greedy_die
from Multiplayer.random_contest import greedy_dice_scores
from Multiplayer.shared import distribute_winnings, finalize_battle


TARGET_SCORE = 3_000
ROUND_SECONDS = 120


class GreedyDiceForfeitView(View):
    def __init__(self, game: GreedyDiceBattleView, player_id: int):
        super().__init__(timeout=30)
        self.game = game
        self.player_id = player_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.player_id

    @discord.ui.button(label="確認退出", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: Button) -> None:
        if self.is_finished():
            return
        self.stop()
        await self.game.forfeit(interaction)

    @discord.ui.button(label="繼續遊玩", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: Button) -> None:
        if self.is_finished():
            return
        self.stop()
        await interaction.response.edit_message(content="已取消退出。", view=None)


class GreedyDiceBattleView(View):
    def __init__(self, match: BattleMatch):
        super().__init__(timeout=None)
        self.match = match
        self.totals = dict.fromkeys(match.participants, 0)
        self.round_points: dict[int, int] = {}
        self.remaining_dice: dict[int, int] = {}
        self.last_rolls: dict[int, tuple[str, list[str]]] = {}
        self.last_round_summary = ""
        self.standing: set[int] = set()
        self.busted: set[int] = set()
        self.forfeited: set[int] = set()
        self.finished = False
        self.message: discord.Message | None = None
        self.round_number = 0
        self.round_task: asyncio.Task | None = None
        self.update_lock = asyncio.Lock()
        self.start_new_round()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id in self.match.participants:
            return True
        await interaction.response.send_message("你未加入此戰局。", ephemeral=True)
        return False

    def bank_points(self, uid: int) -> None:
        self.totals[uid] += self.round_points[uid]
        self.round_points[uid] = 0

    def player_state(self, uid: int) -> str:
        if uid in self.forfeited:
            return "🏳️ 已退出"
        if uid in self.busted:
            return "💥 爆骰"
        if uid in self.standing:
            return "🔒 已收分"
        return "待收分" if self.round_points[uid] else "行動中"

    def player_status(self, uid: int) -> str:
        banked = self.totals[uid]
        pending = self.round_points[uid]
        filled = min(10, banked * 10 // TARGET_SCORE)
        bar = "▰" * filled + "▱" * (10 - filled)
        score = self.score_status(uid)
        if self.can_play(uid):
            score += f" {self.remaining_dice[uid]}🎲"
        lines = [f"<@{uid}>", score, f"`{bar}`"]
        if uid in self.last_rolls:
            note, scoring_lines = self.last_rolls[uid]
            lines.append(note)
            lines.extend(scoring_lines)
        if self.can_play(uid) and pending and banked + pending >= TARGET_SCORE:
            lines.append("收分即可達標")
        return "\n".join(lines)

    def score_status(self, uid: int) -> str:
        if uid in self.forfeited:
            return "累計0(+0)"
        previous = self.round_start_totals[uid]
        total = self.totals[uid] + self.round_points[uid]
        current = total - previous
        return f"累計{total}({current:+d})"

    def build_status_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title=f"🎲 貪婪骰 · 第 {self.round_number} 回合",
            description=f"目標 **{TARGET_SCORE:,} 分** · <t:{self.round_deadline}:R> 自動收分",
            color=0x147D72,
        )
        for uid in self.match.participants:
            embed.add_field(name=self.player_state(uid), value=self.player_status(uid), inline=True)
        if self.last_round_summary:
            embed.add_field(name=f"第 {self.round_number - 1} 回合結算", value=self.last_round_summary, inline=False)
        return embed

    def start_new_round(self) -> None:
        self.round_number += 1
        self.round_start_totals = self.totals.copy()
        self.remaining_dice = {uid: 0 if uid in self.forfeited else 6 for uid in self.match.participants}
        self.round_points = dict.fromkeys(self.match.participants, 0)
        self.standing.clear()
        self.busted.clear()
        self.last_rolls.clear()
        self.round_deadline = int(time.time()) + ROUND_SECONDS
        self.round_task = asyncio.create_task(self.round_timer(self.round_number))

    def cancel_round_timer(self) -> None:
        if self.round_task is not None and self.round_task is not asyncio.current_task():
            self.round_task.cancel()
        self.round_task = None

    async def round_timer(self, round_number: int) -> None:
        try:
            await asyncio.sleep(ROUND_SECONDS)
        except asyncio.CancelledError:
            return

        async with self.update_lock:
            if not self.finished and self.match.active and round_number == self.round_number:
                await self.conclude_round(timed_out=True)

    def can_play(self, uid: int) -> bool:
        return uid not in self.standing and uid not in self.busted and uid not in self.forfeited

    async def refresh_board(self) -> None:
        if self.message:
            await self.message.edit(embed=self.build_status_embed(), view=self)

    async def update_after_action(self, round_number: int) -> None:
        async with self.update_lock:
            if self.finished or round_number != self.round_number:
                return
            if any(self.can_play(uid) for uid in self.match.participants):
                await self.refresh_board()
            else:
                await self.conclude_round()

    async def conclude_round(self, *, timed_out: bool = False) -> None:
        self.cancel_round_timer()
        entries = []
        for uid in self.match.participants:
            state = ""
            if uid in self.forfeited:
                entries.append(f"<@{uid}> · 退出")
                continue
            if uid in self.busted:
                state = " · 爆骰"
            elif timed_out and self.can_play(uid):
                state = " · 自動收分"
            self.bank_points(uid)
            entry = f"<@{uid}> · {self.score_status(uid)}{state}"
            if uid in self.last_rolls:
                note, _ = self.last_rolls[uid]
                entry += f"\n{note}"
            entries.append(entry)
        self.last_round_summary = "\n".join(entries)

        eligible = [uid for uid in self.match.participants if uid not in self.forfeited]
        if len(eligible) <= 1 or any(self.totals[uid] >= TARGET_SCORE for uid in eligible):
            await self.finish_round()
        else:
            self.start_new_round()
            await self.refresh_board()

    async def finish_round(self) -> None:
        if self.finished:
            return
        self.finished = True
        self.cancel_round_timer()
        for uid in self.match.participants:
            self.bank_points(uid)

        eligible_totals = {uid: score for uid, score in self.totals.items() if uid not in self.forfeited}
        top_score = max(eligible_totals.values(), default=0)
        sole_survivor = len(eligible_totals) == 1
        winners = [
            uid for uid, score in eligible_totals.items()
            if sole_survivor or (score == top_score and score > 0)
        ]
        if winners:
            payout_text = distribute_winnings(self.match, winners)
            if sole_survivor:
                payout_text = f"其他玩家已退出，<@{winners[0]}> 獲勝。\n\n{payout_text}"
        elif eligible_totals:
            payout_text = "無人達成有效得分，彩池沒收。"
        else:
            payout_text = "所有玩家棄權，彩池沒收。"

        result_embed = discord.Embed(title="🎲 貪婪骰 · 結果", description=payout_text, color=0x147D72)
        totals_text = []
        for uid, score in sorted(self.totals.items(), key=lambda player: player[1], reverse=True):
            marker = "🏆 " if uid in winners else ""
            status = " · 已退出" if uid in self.forfeited else ""
            totals_text.append(f"{marker}<@{uid}> · **{score:,} 分**{status}")
        result_embed.add_field(name="最終排名", value="\n".join(totals_text), inline=False)
        if self.last_round_summary:
            result_embed.add_field(name=f"第 {self.round_number} 回合結算", value=self.last_round_summary, inline=False)

        self.stop()
        await finalize_battle(self.match, "已結算", result_message=self.message, result_embed=result_embed)

    def can_submit(self, uid: int) -> bool:
        return not self.finished and self.match.active and self.can_play(uid)

    async def record_roll(self, interaction: discord.Interaction) -> None:
        uid = interaction.user.id
        if not self.can_submit(uid):
            await interaction.response.defer()
            return
        round_number = self.round_number
        roll = [random.randint(1, 6) for _ in range(self.remaining_dice[uid])]
        scores = greedy_dice_scores(roll)
        gained = sum(score.single_points + score.set_bonus for score in scores)
        scoring_dice = sum(score.count for score in scores)
        faces = " ".join(format_greedy_die(value) for value in roll)
        if gained == 0:
            lost = self.round_points[uid]
            self.busted.add(uid)
            self.round_points[uid] = 0
            self.remaining_dice[uid] = 0
            note = f"{faces} · 爆骰 · 待收 {lost:,} 分歸零"
        else:
            self.round_points[uid] += gained
            remaining = self.remaining_dice[uid] - scoring_dice
            self.remaining_dice[uid] = remaining or 6
            note = f"{faces}\n本次擲骰 **+{gained:,} 分**"
            if remaining == 0:
                note += " · 補滿 6 顆"
        scoring_lines = []
        for score in scores:
            points = []
            if score.single_points:
                points.append(f"單顆 +{score.single_points:,}")
            if score.set_bonus:
                points.append(f"同點 +{score.set_bonus:,}")
            scoring_lines.append(f"↳ {format_greedy_die(score.face)} ×{score.count} · {' · '.join(points)}")
        self.last_rolls[uid] = (note, scoring_lines)
        await interaction.response.defer()
        await self.update_after_action(round_number)

    async def stop_and_bank(self, interaction: discord.Interaction) -> None:
        uid = interaction.user.id
        if not self.can_submit(uid):
            await interaction.response.defer()
            return
        round_number = self.round_number
        self.bank_points(uid)
        self.standing.add(uid)
        await interaction.response.defer()
        await self.update_after_action(round_number)

    async def forfeit(self, interaction: discord.Interaction) -> None:
        uid = interaction.user.id
        await interaction.response.defer()
        async with self.update_lock:
            if self.finished or not self.match.active or uid in self.forfeited:
                status = "這局已結束，或你已經退出。"
            else:
                self.forfeited.add(uid)
                self.round_points[uid] = 0
                self.totals[uid] = 0
                self.remaining_dice[uid] = 0
                self.last_rolls.pop(uid, None)
                status = "已退出這局。"
                if len(self.match.participants) - len(self.forfeited) == 1 or not any(
                    self.can_play(player) for player in self.match.participants
                ):
                    await self.conclude_round()
                else:
                    await self.refresh_board()
        await interaction.edit_original_response(content=status, view=None)

    @discord.ui.button(label="擲骰", style=discord.ButtonStyle.primary, emoji="🎲", row=0)
    async def roll_button(self, interaction: discord.Interaction, button: Button):
        await self.record_roll(interaction)

    @discord.ui.button(label="收分並停手", style=discord.ButtonStyle.success, emoji="🔒", row=0)
    async def bank_button(self, interaction: discord.Interaction, button: Button):
        await self.stop_and_bank(interaction)

    @discord.ui.button(label="我的分數", style=discord.ButtonStyle.secondary, emoji="📊", row=0)
    async def status_button(self, interaction: discord.Interaction, button: Button):
        uid = interaction.user.id
        await interaction.response.send_message(
            f"{self.player_state(uid)}\n{self.player_status(uid)}", ephemeral=True,
        )

    @discord.ui.button(label="退出本局", style=discord.ButtonStyle.danger, emoji="🏳️", row=1)
    async def forfeit_button(self, interaction: discord.Interaction, button: Button):
        uid = interaction.user.id
        if self.finished or not self.match.active or uid in self.forfeited:
            await interaction.response.send_message("這局已結束，或你已經退出。", ephemeral=True)
            return
        await interaction.response.send_message(
            "退出後會放棄本局下注與獎勵。確定要退出嗎？",
            view=GreedyDiceForfeitView(self, uid), ephemeral=True,
        )
