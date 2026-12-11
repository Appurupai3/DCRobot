"""Two-player Discord chess."""

from __future__ import annotations

import asyncio
import re

import chess
import discord
from discord.ui import Button, Modal, TextInput, View

from dcrbot.battle import BattleMatch
from Multiplayer.chess_board import BOARD_FILENAME, render_chess_board
from Multiplayer.shared import distribute_winnings, finalize_battle, refund_contributions


COORDINATE_MOVE = re.compile(r"([a-h][1-8])[\s-]*([a-h][1-8])=?([qrbn])?", re.IGNORECASE)
SIDE_LABELS = {chess.WHITE: "白棋", chess.BLACK: "黑棋"}
DRAW_REASONS = {
    chess.Termination.STALEMATE: "逼和",
    chess.Termination.INSUFFICIENT_MATERIAL: "棋力不足",
    chess.Termination.SEVENTYFIVE_MOVES: "七十五步規則",
    chess.Termination.FIVEFOLD_REPETITION: "五次局面重複",
    chess.Termination.FIFTY_MOVES: "五十步規則",
    chess.Termination.THREEFOLD_REPETITION: "三次局面重複",
}


class ChessMoveModal(Modal):
    def __init__(self, game: ChessBattleView):
        super().__init__(title="♟️ 西洋棋走棋")
        self.game = game
        self.ply = game.board.ply()
        self.move = TextInput(label="走法", placeholder="例如 e2e4、e2 e4、Nf3 或 O-O", max_length=20)
        self.add_item(self.move)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.game.handle_move(interaction, self.move.value, self.ply)


class ChessBattleView(View):
    def __init__(self, match: BattleMatch):
        super().__init__(timeout=600)
        self.match = match
        opponent = next(uid for uid in match.participants if uid != match.host_id)
        self.players = {chess.WHITE: match.host_id, chess.BLACK: opponent}
        self.board = chess.Board()
        self.last_notation = ""
        self.message: discord.Message | None = None
        self.lock = asyncio.Lock()

    @property
    def current_player(self) -> int:
        return self.players[self.board.turn]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id in self.players.values():
            return True
        await interaction.response.send_message("你不是這局的玩家。", ephemeral=True)
        return False

    def parse_move(self, text: str) -> chess.Move:
        text = text.strip()
        coordinates = COORDINATE_MOVE.fullmatch(text)
        if coordinates:
            source, target, promotion = coordinates.groups()
            move = chess.Move.from_uci(f"{source}{target}{promotion or ''}".lower())
            if promotion is None and move not in self.board.legal_moves:
                move = chess.Move(move.from_square, move.to_square, promotion=chess.QUEEN)
        else:
            move = self.board.parse_san(text)
        if move not in self.board.legal_moves:
            raise ValueError("Illegal chess move")
        return move

    def build_status_embed(self, status: str | None = None) -> discord.Embed:
        if status is None:
            status = f"輪到{SIDE_LABELS[self.board.turn]} <@{self.current_player}>"
            if self.board.is_check():
                status += " · 將軍"
        embed = discord.Embed(title="♟️ 西洋棋", description=status, color=0x386851)
        for color, uid in self.players.items():
            embed.add_field(name=SIDE_LABELS[color], value=f"<@{uid}>", inline=True)
        if self.last_notation:
            embed.add_field(name="上一手", value=self.last_notation, inline=True)
        embed.set_image(url=f"attachment://{BOARD_FILENAME}")
        return embed

    def render_board_file(self) -> discord.File:
        side = SIDE_LABELS[self.board.turn]
        status = f"{side}被將軍" if self.board.is_check() else f"{side}走棋"
        if not self.match.active:
            status = "對局結束"
        return render_chess_board(self.board, status, self.last_notation)

    async def finish_game(self, status: str, winners: list[int], *, timed_out: bool = False) -> None:
        if not self.match.active:
            return
        self.match.active = False
        self.stop()
        if timed_out:
            refund_contributions(self.match)
            payout = "已退回所有下注。"
        else:
            payout = distribute_winnings(self.match, winners)
        embed = self.build_status_embed(status)
        embed.add_field(name="結算", value=payout, inline=False)
        await finalize_battle(
            self.match, status, result_message=self.message, result_embed=embed,
            attachments=[self.render_board_file()] if self.message else None,
        )

    async def finish_outcome(self, outcome: chess.Outcome) -> None:
        if outcome.winner is None:
            reason = DRAW_REASONS[outcome.termination]
            await self.finish_game(f"和棋 · {reason}", [])
        else:
            winner = self.players[outcome.winner]
            await self.finish_game(f"將死 · <@{winner}> 獲勝", [winner])

    async def handle_move(self, interaction: discord.Interaction, text: str, ply: int) -> None:
        await interaction.response.defer()
        async with self.lock:
            if not self.match.active or interaction.user.id != self.current_player or ply != self.board.ply():
                await interaction.followup.send("棋局已更新，請從最新棋盤走棋。", ephemeral=True)
                return
            try:
                move = self.parse_move(text)
            except ValueError:
                await interaction.followup.send("這一步走不了。請確認棋盤與座標，例如 e2e4。", ephemeral=True)
                return

            previous_notation = self.last_notation
            self.last_notation = self.board.san(move)
            self.board.push(move)
            outcome = self.board.outcome()
            if outcome:
                await self.finish_outcome(outcome)
            elif self.message:
                try:
                    await self.message.edit(
                        embed=self.build_status_embed(), attachments=[self.render_board_file()], view=self,
                    )
                except discord.HTTPException:
                    self.board.pop()
                    self.last_notation = previous_notation
                    await interaction.followup.send("棋盤更新失敗，請再送出一次這個走法。", ephemeral=True)

    async def on_timeout(self) -> None:
        async with self.lock:
            await self.finish_game("閒置逾時", [], timed_out=True)

    @discord.ui.button(label="走棋", style=discord.ButtonStyle.primary, emoji="♟️")
    async def move_button(self, interaction: discord.Interaction, button: Button) -> None:
        if not self.match.active or interaction.user.id != self.current_player:
            await interaction.response.send_message("請等輪到你走棋。", ephemeral=True)
            return
        await interaction.response.send_modal(ChessMoveModal(self))

    @discord.ui.button(label="申請和棋", style=discord.ButtonStyle.secondary)
    async def draw_button(self, interaction: discord.Interaction, button: Button) -> None:
        await interaction.response.defer()
        async with self.lock:
            if self.match.active and interaction.user.id == self.current_player:
                outcome = self.board.outcome(claim_draw=True)
                if outcome and outcome.winner is None:
                    await self.finish_outcome(outcome)
                    return
            await interaction.followup.send("目前無法申請和棋。", ephemeral=True)

    @discord.ui.button(label="投降", style=discord.ButtonStyle.danger, emoji="🏳️")
    async def resign_button(self, interaction: discord.Interaction, button: Button) -> None:
        await interaction.response.defer()
        async with self.lock:
            uid = interaction.user.id
            if not self.match.active or uid not in self.players.values():
                await interaction.followup.send("本局已結束，或你未加入。", ephemeral=True)
                return
            winner = next(player for player in self.players.values() if player != uid)
            await self.finish_game(f"<@{uid}> 投降 · <@{winner}> 獲勝", [winner])
