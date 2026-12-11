"""Pillow rendering for the Discord chess board."""

from functools import lru_cache
from io import BytesIO
from pathlib import Path

import chess
import discord
from PIL import Image, ImageDraw, ImageFont


BOARD_FILENAME = "chess_board.png"
BOARD_FONT = Path(__file__).resolve().parents[1] / "font" / "GenSekiGothic2.ttc"
SQUARE_SIZE = 68

# All pieces share a base. The silhouettes are drawn at their native board size.
PIECE_BODIES = {
    chess.PAWN: [(26, 25), (38, 25), (41, 43), (47, 51), (17, 51), (23, 43)],
    chess.KNIGHT: [(14, 49), (20, 35), (29, 28), (20, 29), (13, 25), (23, 13),
                   (25, 7), (32, 12), (42, 13), (48, 23), (51, 49)],
    chess.ROOK: [(15, 13), (23, 13), (23, 20), (28, 20), (28, 13), (36, 13), (36, 20),
                 (41, 20), (41, 13), (49, 13), (49, 27), (43, 31), (44, 47), (49, 51),
                 (15, 51), (20, 47), (21, 31), (15, 27)],
    chess.BISHOP: [(32, 7), (43, 17), (43, 24), (38, 31), (39, 40), (47, 51),
                   (17, 51), (25, 40), (26, 31), (21, 24), (21, 17)],
    chess.QUEEN: [(13, 18), (24, 28), (32, 12), (40, 28), (51, 18), (44, 38),
                  (43, 44), (48, 51), (16, 51), (21, 44), (20, 38)],
    chess.KING: [(17, 25), (24, 20), (32, 23), (40, 20), (47, 25), (44, 36),
                 (42, 44), (48, 51), (16, 51), (22, 44), (20, 36)],
}


@lru_cache(maxsize=12)
def piece_image(piece: chess.Piece) -> Image.Image:
    image = Image.new("RGBA", (64, 64))
    draw = ImageDraw.Draw(image)
    if piece.color:
        fill, outline, detail = "#FFF0D4", "#594936", "#AD8E66"
    else:
        fill, outline, detail = "#30353C", "#171C22", "#86909B"
    kind = piece.piece_type
    draw.polygon(PIECE_BODIES[kind], fill=fill, outline=outline, width=2)
    if kind == chess.PAWN:
        draw.ellipse((23, 12, 41, 30), fill=fill, outline=outline, width=2)
    elif kind == chess.KNIGHT:
        draw.line((40, 21, 43, 28, 45, 44), fill=detail, width=2)
        draw.ellipse((27, 18, 30, 21), fill=detail)
    elif kind == chess.ROOK:
        draw.line((21, 32, 43, 32), fill=detail, width=2)
    elif kind == chess.BISHOP:
        draw.line((35, 14, 28, 23), fill=detail, width=3)
        draw.line((26, 32, 38, 32), fill=detail, width=2)
    elif kind == chess.QUEEN:
        for x, y in ((13, 17), (32, 10), (51, 17)):
            draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=fill, outline=outline)
        draw.line((21, 38, 43, 38), fill=detail, width=2)
    elif kind == chess.KING:
        draw.polygon([(25, 9), (29, 9), (29, 4), (35, 4), (35, 9), (39, 9),
                      (39, 15), (35, 15), (35, 23), (29, 23), (29, 15), (25, 15)],
                     fill=fill, outline=outline, width=2)
        draw.line((22, 37, 42, 37), fill=detail, width=2)

    draw.rounded_rectangle((13, 49, 51, 55), radius=2, fill=fill, outline=outline, width=2)
    draw.rounded_rectangle((10, 55, 54, 60), radius=2, fill=fill, outline=outline, width=2)
    return image


def render_chess_board(board: chess.Board, status: str, last_notation: str) -> discord.File:
    width, height = 644, 710
    left, top, size = 50, 90, SQUARE_SIZE
    right, bottom = left + 8 * size, top + 8 * size
    image = Image.new("RGB", (width, height), "#242D28")
    draw = ImageDraw.Draw(image)
    title = ImageFont.truetype(str(BOARD_FONT), 32)
    labels = ImageFont.truetype(str(BOARD_FONT), 19)
    draw.text((left, 40), "西洋棋", font=title, anchor="lm", fill="#FCEDD6")
    draw.text((right, 40), status, font=labels, anchor="rm", fill="#DBE0CD")
    draw.rounded_rectangle((left - 4, top - 4, right + 3, bottom + 3),
                           radius=4, fill="#111914")

    last_move = board.peek() if board.move_stack else None
    highlighted = {last_move.from_square, last_move.to_square} if last_move else set()
    checked_king = board.king(board.turn) if board.is_check() else None
    for row in range(8):
        rank = 7 - row
        y = top + row * size
        for col in range(8):
            x = left + col * size
            square = chess.square(col, rank)
            light = (row + col) % 2 == 0
            fill = "#E9D7AF" if light else "#A27B54"
            if square in highlighted:
                fill = "#D1BC63" if light else "#AC9135"
            if square == checked_king:
                fill = "#CE7167"
            draw.rectangle((x, y, x + size - 1, y + size - 1), fill=fill)
            piece = board.piece_at(square)
            if piece:
                sprite = piece_image(piece)
                image.paste(sprite, (x + 2, y + 2), sprite)

        for x in (left - 24, right + 24):
            draw.text((x, y + size // 2), str(rank + 1), font=labels, anchor="mm", fill="#DFE4D6")
    for col, name in enumerate(chess.FILE_NAMES):
        x = left + col * size + size // 2
        for y in (top - 18, bottom + 20):
            draw.text((x, y), name, font=labels, anchor="mm", fill="#DFE4D6")

    if last_notation:
        draw.rounded_rectangle((left, 673, left + 14, 687), radius=3, fill="#D1BC63")
        draw.text((left + 24, 680), f"上一手 {last_notation}", font=labels, anchor="lm", fill="#DFE4D6")
    if checked_king is not None:
        draw.rounded_rectangle((right - 72, 673, right - 58, 687), radius=3, fill="#CE7167")
        draw.text((right, 680), "將軍", font=labels, anchor="rm", fill="#DFE4D6")

    buffer = BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    return discord.File(buffer, filename=BOARD_FILENAME)
