from __future__ import annotations

from io import BytesIO

import discord
from PIL import Image, ImageOps

from Multiplayer.games import BATTLE_GAME_EMOJIS, GOMOKU_HOST_ORDERS, get_battle_game_max_players
from dcrbot.achievements import unlock_new_achievement_records
from dcrbot.battle import BATTLE_GAMES, BattleMatch, active_battles
from dcrbot.storage import append_game_record, load_data, save_data


_bot_client: discord.Client | None = None


def configure_multiplayer_bot(client: discord.Client) -> None:
    global _bot_client
    _bot_client = client


def _get_bot_client() -> discord.Client:
    if _bot_client is None:
        raise RuntimeError("多人遊戲模組尚未設定 Discord bot client")
    return _bot_client


async def load_discord_avatar_image(user: discord.abc.User, size: int = 128) -> Image.Image:
    """Load a Discord user's avatar as a Pillow image with robust CDN format fallbacks."""
    assets = [
        asset
        for asset in (
            getattr(user, "display_avatar", None),
            getattr(user, "avatar", None),
            getattr(user, "default_avatar", None),
        )
        if asset is not None
    ]
    seen_urls: set[str] = set()
    for asset in assets:
        variants = []
        try:
            variants.append(asset.with_size(size).with_static_format("png"))
        except Exception:
            pass
        try:
            variants.append(asset.replace(size=size, format="png", static_format="png"))
        except Exception:
            pass
        variants.append(asset)
        for variant in variants:
            url = getattr(variant, "url", repr(variant))
            if url in seen_urls:
                continue
            seen_urls.add(url)
            try:
                avatar_bytes = await variant.read()
                avatar = Image.open(BytesIO(avatar_bytes))
                avatar.load()
                return ImageOps.exif_transpose(avatar).convert("RGB")
            except Exception:
                continue
    raise ValueError("無法讀取 Discord 頭像")


def format_battle_game_list() -> str:
    return "\n".join(f"• {info['name']}: {info['desc']}" for info in BATTLE_GAMES.values())


def build_battle_embed(match: BattleMatch, status_text: str) -> discord.Embed:
    game_info = BATTLE_GAMES.get(match.game_key, {"name": match.game_key, "desc": ""})
    emoji = BATTLE_GAME_EMOJIS.get(match.game_key, "⚔️")
    embed = discord.Embed(
        title=f"{emoji} 戰局 #{match.id}｜{game_info['name']}",
        description=status_text,
        color=discord.Color.orange(),
    )
    max_players = get_battle_game_max_players(match.game_key)
    players = "、".join(f"<@{uid}>" for uid in match.participants)
    embed.add_field(name="每人下注", value=f"${match.bet:,}", inline=True)
    embed.add_field(name="彩池", value=f"${match.pot:,}", inline=True)
    if match.game_key == "gomoku" and match.active and not match.started:
        embed.add_field(name="房主持棋", value=GOMOKU_HOST_ORDERS[match.gomoku_host_order], inline=True)
    embed.add_field(name=f"玩家 · {len(match.participants)}/{max_players}", value=players, inline=False)
    return embed


def refund_contributions(match: BattleMatch):
    users = load_data()
    for uid, amount in match.contributions.items():
        users.setdefault(str(uid), {"wallet": 0, "bank": 0})
        users[str(uid)]["wallet"] += amount
    save_data(users)


def distribute_winnings(match: BattleMatch, winners: list[int]) -> str:
    game_label = BATTLE_GAMES.get(match.game_key, {}).get("name", match.game_key)
    game_name = f"多人遊戲：{game_label}"
    users = load_data()

    if not winners:
        for uid, amount in match.contributions.items():
            user_data = users.setdefault(str(uid), {"wallet": 0, "bank": 0})
            user_data["wallet"] += amount
            append_game_record(
                users,
                str(uid),
                game_name=game_name,
                result="平手退還",
                bet=amount,
                delta=0,
                balance=user_data["wallet"],
                details="戰局平手，已退回下注。",
            )
        save_data(users)
        return "戰局平手，已退回所有下注。" + _battle_achievement_text(match, game_name)

    share = match.pot // len(winners)
    remainder = match.pot - (share * len(winners))
    gains: dict[int, int] = {}
    for idx, uid in enumerate(winners):
        gain = share + (remainder if idx == 0 else 0)
        gains[uid] = gain
        users.setdefault(str(uid), {"wallet": 0, "bank": 0})["wallet"] += gain

    for uid, contribution in match.contributions.items():
        user_data = users.setdefault(str(uid), {"wallet": 0, "bank": 0})
        gain = gains.get(uid, 0)
        is_winner = uid in winners
        append_game_record(
            users,
            str(uid),
            game_name=game_name,
            result="勝利" if is_winner else "失敗",
            bet=contribution,
            delta=gain - contribution,
            balance=user_data["wallet"],
            details=f"彩池 ${match.pot}；{'分得 $' + str(gain) if is_winner else '未分得彩池'}。",
        )
    save_data(users)

    winner_text = "、".join(f"<@{uid}>" for uid in winners)
    return (
        f"🎉 {winner_text} 贏得彩池 ${match.pot}！每人分得約 ${share}。"
        + _battle_achievement_text(match, game_name)
    )


def _battle_achievement_text(match: BattleMatch, game_name: str) -> str:
    lines = []
    for uid in match.contributions:
        unlocks = unlock_new_achievement_records(str(uid), game_name)
        if unlocks:
            first = unlocks[0]
            more = f" 等 {len(unlocks)} 項成就" if len(unlocks) > 1 else ""
            lines.append(f"<@{uid}> · {first.icon} **{first.title}**{more}")
    return "\n\n🏆 **新解鎖**\n" + "\n".join(lines) if lines else ""


async def finalize_battle(
    match: BattleMatch,
    status_text: str,
    *,
    replay: bool = True,
    result_message: discord.Message | None = None,
    result_embed: discord.Embed | None = None,
    attachments: list[discord.File] | None = None,
) -> None:
    from dcrbot.multiplayer import BattlePostGameView, BattleRulesView

    match.active = False
    active_battles.pop(match.id, None)
    if replay and result_message:
        embed = result_embed or (result_message.embeds[0] if result_message.embeds else build_battle_embed(match, status_text))
        view = BattlePostGameView(match)
        view.message = result_message
        embed = view.with_options(embed)
        try:
            if attachments is None:
                await result_message.edit(embed=embed, view=view)
            else:
                await result_message.edit(embed=embed, view=view, attachments=attachments)
            replay = False
        except discord.HTTPException:
            view.stop()

    if match.message and match.message != result_message:
        embed = build_battle_embed(match, status_text)
        view = BattlePostGameView(match) if replay else BattleRulesView(match.game_key)
        if isinstance(view, BattlePostGameView):
            view.message = match.message
            embed = view.with_options(embed)
        try:
            await match.message.edit(embed=embed, view=view)
        except discord.HTTPException:
            view.stop()
