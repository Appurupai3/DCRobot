from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path
import random
from typing import Optional

import discord
from discord.ui import Button, View
from PIL import Image, ImageDraw, ImageFont, ImageOps

from dcrbot.battle import BattleMatch
from Multiplayer.shared import distribute_winnings, finalize_battle, load_discord_avatar_image


def draw_blackjack_card() -> int:
    return random.randint(1, 13)


def format_blackjack_value(card: int) -> str:
    return {1: "A", 11: "J", 12: "Q", 13: "K"}.get(card, str(card))


def format_blackjack_hand(cards: list[int]) -> str:
    return ", ".join(format_blackjack_value(c) for c in cards)


def blackjack_total(cards: list[int]) -> int:
    total = sum(min(card, 10) for card in cards)
    return total + 10 if total <= 11 and 1 in cards else total


TABLE_FILENAME = "blackjack_table.png"
TABLE_FONT = Path(__file__).resolve().parents[1] / "font" / "GenSekiGothic2.ttc"


class BlackjackBattleView(View):
    def __init__(self, match: BattleMatch):
        super().__init__(timeout=120)
        self.match = match
        self.hands: dict[int, list[int]] = {uid: [draw_blackjack_card(), draw_blackjack_card()] for uid in match.participants}
        self.standing: set[int] = set()
        self.surrendered: set[int] = set()
        self.message: Optional[discord.Message] = None
        self.update_lock = asyncio.Lock()
        self.display_names: dict[int, str] = {}
        self.avatars: dict[int, Image.Image] = {}

    async def load_player_profiles(self, guild: discord.Guild | None, client: discord.Client) -> None:
        async def load_profile(uid: int) -> None:
            user = guild.get_member(uid) if guild else None
            if user is None and guild is not None:
                try:
                    user = await guild.fetch_member(uid)
                except discord.HTTPException:
                    pass
            if user is None:
                user = client.get_user(uid)
                if user is None:
                    try:
                        user = await client.fetch_user(uid)
                    except discord.HTTPException:
                        return
            name = " ".join(user.display_name.split())
            if name:
                self.display_names[uid] = name
            try:
                self.avatars[uid] = await load_discord_avatar_image(user, size=64)
            except ValueError:
                pass

        try:
            await asyncio.wait_for(asyncio.gather(*(load_profile(uid) for uid in self.match.participants)), timeout=4)
        except asyncio.TimeoutError:
            pass

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id not in self.match.participants:
            await interaction.response.send_message("❌ 你未加入此戰局。", ephemeral=True)
            return False
        return True

    async def on_timeout(self) -> None:
        async with self.update_lock:
            await self.finish_round()

    def player_state(self, uid: int) -> str:
        total = blackjack_total(self.hands[uid])
        if uid in self.surrendered:
            return "投降"
        if total > 21:
            return "爆牌"
        if uid in self.standing:
            return "停牌"
        return "行動中"

    def player_status(self, uid: int) -> str:
        hidden_count = max(len(self.hands[uid]) - 1, 0)
        first_card = format_blackjack_value(self.hands[uid][0])
        return f"<@{uid}> · 亮牌 {first_card} · 蓋牌 {hidden_count} 張 · {self.player_state(uid)}"

    def everyone_resolved(self) -> bool:
        return all(self.player_state(uid) != "行動中" for uid in self.match.participants)

    def build_status_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="🃏 21 點戰局",
            color=discord.Color.dark_green(),
        )
        lines = [self.player_status(uid) for uid in self.match.participants]
        embed.add_field(name="牌局", value="\n".join(lines), inline=False)
        embed.set_image(url=f"attachment://{TABLE_FILENAME}")
        return embed

    def render_table(self, *, reveal: bool = False, winners: list[int] | None = None) -> discord.File:
        players = self.match.participants
        height = 105 + 146 * ((len(players) + 1) // 2)
        image = Image.new("RGB", (816, height), "#102B25")
        draw = ImageDraw.Draw(image)
        title_font = ImageFont.truetype(str(TABLE_FONT), 34)
        label_font = ImageFont.truetype(str(TABLE_FONT), 22)
        rank_font = ImageFont.truetype(str(TABLE_FONT), 27)
        draw.rounded_rectangle((10, 10, 805, height - 11), radius=24, outline="#517060", width=2)
        draw.text((30, 30), "21 點", font=title_font, fill="#F7ECD2")
        phase = "開牌結算" if reveal else "牌局進行中"
        draw.text((785, 48), f"{phase}  ·  {len(players)} 人", font=label_font, anchor="rm", fill="#BCD2C2")

        for index, uid in enumerate(players):
            x = 28 + (index % 2) * 386
            y = 90 + (index // 2) * 146
            hand = self.hands[uid]
            state = self.player_state(uid)
            won = winners is not None and uid in winners
            if reveal and state == "行動中":
                state = "完成"
            if won:
                state = "勝出"
            if reveal:
                state = f"{state} · {blackjack_total(hand)} 點"
            draw.rounded_rectangle(
                (x, y, x + 373, y + 128), radius=12, fill="#1A3930",
                outline="#E5C481" if won else "#405F51", width=2,
            )
            avatar_box = (x + 13, y + 8, x + 42, y + 37)
            if uid in self.avatars:
                avatar = ImageOps.fit(self.avatars[uid], (30, 30))
                mask = Image.new("L", avatar.size)
                ImageDraw.Draw(mask).ellipse((0, 0, 29, 29), fill=255)
                image.paste(avatar, avatar_box[:2], mask)
            else:
                draw.ellipse(avatar_box, fill="#36584A")
                draw.ellipse((x + 24, y + 14, x + 31, y + 21), fill="#BCD2C2")
                draw.rounded_rectangle((x + 21, y + 23, x + 34, y + 31), radius=5, fill="#BCD2C2")

            name = self.display_names.get(uid, f"玩家 {index + 1:02d}")
            name_width = 292 - draw.textlength(state, font=label_font)
            if draw.textlength(name, font=label_font) > name_width:
                while draw.textlength(name + "…", font=label_font) > name_width:
                    name = name[:-1]
                name += "…"
            draw.text((x + 51, y + 23), name, font=label_font, anchor="lm", fill="#F7ECD2")
            draw.text((x + 358, y + 23), state, font=label_font, anchor="rm",
                      fill="#E5C481" if won else "#BCD2C2")

            for card_index, card in enumerate(hand[:6]):
                left = x + 13 + 49 * card_index
                bounds = (left, y + 47, left + 42, y + 112)
                if reveal or card_index == 0:
                    draw.rounded_rectangle(bounds, radius=6, fill="#F7F0DF")
                    draw.text((left + 21, y + 79), format_blackjack_value(card), font=rank_font,
                              anchor="mm", fill="#192D28")
                else:
                    draw.rounded_rectangle(bounds, radius=6, fill="#284F4E", outline="#83A8A0", width=2)
                    cx, cy = left + 21, y + 79
                    draw.polygon(((cx, cy - 10), (cx + 7, cy), (cx, cy + 10), (cx - 7, cy)), fill="#B4CDC4")
            if len(hand) > 6:
                draw.text((x + 330, y + 79), f"+{len(hand) - 6}", font=label_font, anchor="mm", fill="#BCD2C2")

        buffer = BytesIO()
        image.save(buffer, format="PNG")
        buffer.seek(0)
        return discord.File(buffer, filename=TABLE_FILENAME)

    async def refresh_or_finish(self) -> None:
        async with self.update_lock:
            if not self.match.active:
                return
            if self.everyone_resolved():
                await self.finish_round()
            elif self.message:
                await self.message.edit(
                    embed=self.build_status_embed(), attachments=[self.render_table()], view=self,
                )

    async def finish_round(self):
        if not self.match.active:
            return
        self.match.active = False
        self.stop()

        for child in self.children:
            child.disabled = True

        totals = {uid: blackjack_total(self.hands[uid]) for uid in self.match.participants}
        eligible = {uid: total for uid, total in totals.items() if total <= 21 and uid not in self.surrendered}
        best_total = max(eligible.values(), default=None)
        winners = [uid for uid, total in eligible.items() if total == best_total]

        payout_text = distribute_winnings(self.match, winners)
        lines = []
        for uid, total in totals.items():
            state = "勝出" if uid in winners else self.player_state(uid)
            if state == "行動中":
                state = "完成"
            hand_text = format_blackjack_hand(self.hands[uid])
            lines.append(f"<@{uid}> · {hand_text} · **{total} 點** · {state}")

        summary = discord.Embed(title="🃏 21 點戰局結果", description="\n".join(lines), color=discord.Color.dark_green())
        summary.add_field(name="結算", value=payout_text, inline=False)
        summary.set_image(url=f"attachment://{TABLE_FILENAME}")
        await finalize_battle(
            self.match, payout_text, result_message=self.message, result_embed=summary,
            attachments=[self.render_table(reveal=True, winners=winners)] if self.message else None,
        )

    async def can_act(self, interaction: discord.Interaction) -> bool:
        if self.match.active and self.player_state(interaction.user.id) == "行動中":
            return True
        await interaction.response.send_message("⚠️ 你已經結束行動。", ephemeral=True)
        return False

    @discord.ui.button(label="加牌", style=discord.ButtonStyle.primary, emoji="➕")
    async def hit(self, interaction: discord.Interaction, button: Button):
        if not await self.can_act(interaction):
            return
        uid = interaction.user.id
        card = draw_blackjack_card()
        self.hands[uid].append(card)
        total = blackjack_total(self.hands[uid])
        state = "爆牌" if total > 21 else f"目前 {total}"
        await interaction.response.send_message(
            f"你抽到 {format_blackjack_value(card)}，{state}。", ephemeral=True
        )
        await self.refresh_or_finish()

    @discord.ui.button(label="停止加牌", style=discord.ButtonStyle.success, emoji="🛑")
    async def stand(self, interaction: discord.Interaction, button: Button):
        if not await self.can_act(interaction):
            return
        self.standing.add(interaction.user.id)
        await interaction.response.send_message("你選擇停牌。", ephemeral=True)
        await self.refresh_or_finish()

    @discord.ui.button(label="投降", style=discord.ButtonStyle.danger, emoji="🏳️")
    async def surrender(self, interaction: discord.Interaction, button: Button):
        if not await self.can_act(interaction):
            return
        self.surrendered.add(interaction.user.id)
        await interaction.response.send_message("你選擇投降並放棄彩池。", ephemeral=True)
        await self.refresh_or_finish()

    @discord.ui.button(label="目前點數", style=discord.ButtonStyle.secondary, emoji="👁️")
    async def show_total(self, interaction: discord.Interaction, button: Button):
        uid = interaction.user.id
        total = blackjack_total(self.hands[uid])
        cards = format_blackjack_hand(self.hands[uid])
        state = self.player_state(uid)
        await interaction.response.send_message(
            f"你的手牌：{cards}\n目前點數：{total} ({state})",
            ephemeral=True,
        )
