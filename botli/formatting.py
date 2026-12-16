import chess
import chess.engine


def format_move(board: chess.Board, move: chess.Move) -> str:
    if board.turn:
        move_number = f"{board.fullmove_number}."
        return f"{move_number:4} {board.san(move)}"

    move_number = f"{board.fullmove_number}..."
    return f"{move_number:6} {board.san(move)}"


def format_engine_info(info: chess.engine.InfoDict, turn: chess.Color) -> str:
    info_score = info.get("score")
    score = f"{format_score(info_score, turn):7}" if info_score else 7 * " "

    info_depth = info.get("depth")
    info_seldepth = info.get("seldepth")
    depth_str = f"{info_depth}/{info_seldepth}"
    depth = f"{depth_str:7}" if info_depth and info_seldepth else 7 * " "

    info_nodes = info.get("nodes")
    nodes = f"Nodes: {format_number(info_nodes)}" if info_nodes else 14 * " "

    info_nps = info.get("nps")
    nps = f"NPS: {format_number(info_nps)}" if info_nps else 12 * " "

    if info_time := info.get("time"):
        minutes, seconds = divmod(round(info_time, 1), 60)
        time_str = f"MT: {minutes:02.0f}:{seconds:004.1f}"
    else:
        time_str = 11 * " "

    info_hashfull = info.get("hashfull")
    hashfull = 13 * " " if info_hashfull is None else f"Hash: {info_hashfull / 10:5.1f} %"

    info_tbhits = info.get("tbhits")
    tbhits = f"TB: {format_number(info_tbhits)}" if info_tbhits else ""
    delimiter = 4 * " "

    return delimiter.join((score, depth, nodes, nps, time_str, hashfull, tbhits))


def format_number(number: int) -> str:
    units: list[tuple[str, int, int]] = [
        ("T", 1_000_000_000_000, 999_950_000_000),
        ("G", 1_000_000_000, 999_950_000),
        ("M", 1_000_000, 999_950),
        ("k", 1_000, 1_000),
    ]

    for suffix, value, threshold in units:
        if number >= threshold:
            return f"{number / value:5.1f} {suffix}"

    return f"{number:5}  "


def format_score(score: chess.engine.PovScore, turn: chess.Color) -> str:
    if not score.is_mate():
        if cp_score := score.pov(turn).score():
            cp_score /= 100
            return format(cp_score, "+7.2f")

        return "   0.00"

    return str(score.pov(turn))


def format_egtb_info(outcome: str, dtz: int | None = None, dtm: int | None = None, dtc: int | None = None) -> str:
    outcome_str = f"{outcome:>7}"
    dtz_str = f"DTZ: {dtz}" if dtz else ""
    dtm_str = f"DTM: {dtm}" if dtm else ""
    dtc_str = f"DTC: {dtc}" if dtc else ""
    delimiter = 4 * " "

    return delimiter.join(filter(None, [outcome_str, dtz_str, dtm_str, dtc_str]))


def format_book_info(weight: float, learn: int) -> str:
    base_info = f"{weight:>5.0f} %"
    if not learn:
        return base_info

    win = ((learn >> 10) & 0x3FF) / 10.2
    draw = (learn & 0x3FF) / 10.2
    loss = max(100.0 - win - draw, 0.0)

    return f"{base_info}    Performance: {learn >> 20}    WDL: {win:5.1f} % {draw:5.1f} % {loss:5.1f} %"


def format_time_control(initial_seconds: int, increment_seconds: int) -> str:
    initial_time_min = initial_seconds / 60
    if initial_seconds % 60 == 0:
        initial_time_str = str(initial_seconds // 60)
    elif initial_time_min == 0.25:
        initial_time_str = "¼"
    elif initial_time_min == 0.5:
        initial_time_str = "½"
    elif initial_time_min == 0.75:
        initial_time_str = "¾"
    else:
        initial_time_str = str(initial_time_min)

    return f"TC: {initial_time_str}+{increment_seconds}"
