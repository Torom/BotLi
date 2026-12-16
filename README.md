# BotLi

[![Discord](https://dcbadge.limes.pink/api/server/https://discord.gg/6aS945KMFD?style=flat)](https://discord.gg/6aS945KMFD)
[![pytest](https://github.com/Torom/BotLi/actions/workflows/pytest.yml/badge.svg)](https://github.com/Torom/BotLi/actions/workflows/pytest.yml)
[![ty](https://github.com/Torom/BotLi/actions/workflows/ty.yml/badge.svg)](https://github.com/Torom/BotLi/actions/workflows/ty.yml)
[![Ruff](https://github.com/Torom/BotLi/actions/workflows/ruff.yml/badge.svg)](https://github.com/Torom/BotLi/actions/workflows/ruff.yml)

## Overview

**BotLi** is a bot for Lichess. It connects any [UCI](https://backscattering.de/chess/uci/) engine with the [Lichess Bot API](https://lichess.org/api#tag/Bot).

- Plays standard chess, Chess960, `fromPosition`, and all Lichess variants, including correspondence games.
- Supports local Polyglot opening books and online move sources (Lichess Opening Explorer, Lichess Cloud Eval, ChessDB, AtomicDB, and Lichess online tablebases).
- Queries local ChessTB, Syzygy, and Gaviota endgame tablebases directly.
- Allows configuring separate engines and opening books by time control, variant, color, opponent type, rated/casual, and tournament context.
- Supports autonomous bot-vs-bot matchmaking, automatic tournament participation, and in-game chat commands.

If you have found a bug, please [create an issue](https://github.com/Torom/BotLi/issues/new?labels=bug&template=bug_report.md). For discussion, feature requests, and help, join the [BotLi Discord server](https://discord.gg/6aS945KMFD).

## How to install

First, ask yourself if there is a good reason to create another bot. If you are developing your **own engine** or have a cool idea that makes it interesting **for humans** to play against your bot, then BotLi is for you.

Please refrain from creating another Stockfish bot. There are already enough of them, and that is **not** what the Lichess Bot API is intended for.

- Download the repository into the `BotLi` directory: `git clone https://github.com/Torom/BotLi.git`
- Navigate to the directory in cmd/Terminal: `cd BotLi`
- Copy `config.yml.default` to `config.yml`
- Customize `config.yml` according to your needs.

### Recommended: uv

[uv](https://github.com/astral-sh/uv) is a modern Python project manager that handles dependencies and can also install Python itself. The examples below assume that `uv` is used.

- [Install uv](https://github.com/astral-sh/uv?tab=readme-ov-file#installation)
- Install requirements: `uv sync`

### pip

> [!NOTE]
> Only Python 3.11 or later is supported.

Install requirements:

```bash
python3 -m pip install .
```

### Lichess OAuth

- Create an account for your bot on [Lichess.org](https://lichess.org/signup).

> [!NOTE]
> If you have previously played games on an existing account, you will not be able to use it as a bot account.

- Once your account has been created and you are logged in, [create a personal OAuth2 token with the "Play games with the bot API" (`bot:play`) scope](https://lichess.org/account/oauth/token/create?scopes[]=bot:play&description=BotLi) selected.
- Store the displayed token in `config.yml` as the `token` field, or export it via the `LICHESS_BOT_TOKEN` environment variable.

> [!NOTE]
> You won't see this token again on Lichess, so make sure to save it.

### Setup Engine

A separate engine can be configured for each time control and variant (`standard` serves as the default, `variants` as fallback for chess variants). By appending `_white`, `_black`, `_human`, `_bot`, `_rated`, `_casual`, and/or `_tournament`, an engine entry can be restricted to matching games.

Within `config.yml` under `engines`:

- Enter the directory containing the engine executable in `dir` (for example `engines.standard.dir`).
- Enter the executable filename in `name`.
- Adjust `uci_options` depending on your system and engine.

### Setup opening book

To use an opening book, enter a name of your choice and the path to the book at the end of `config.yml` in the `books` section.

In the `opening_books: books` section you only reference the name you chose. Just like engines, different books can be configured per time control, variant, and suffixes (`_white`, `_black`, `_human`, `_bot`, `_rated`, `_casual`, `_tournament`). If no specific entry matches standard chess, `standard` is used.

For example, the `books` section could look like this:

```yaml
books:
  Goi: "./engines/Goi.bin"
  Perfect: "/home/Books/Perfect2021.bin"
  Cerebellum: "Cerebellum.bin"
```

A corresponding `opening_books` section could look like this:

```yaml
opening_books:
  enabled: true
  priority: 400
  books:
    bullet_white:
      selection: uniform_random
      names:
        - Goi
    bullet_black:
      selection: best_move
      names:
        - Goi
        - Cerebellum
    standard:
      selection: weighted_random
      max_depth: 8
      names:
        - Cerebellum
```

## How to control

### CLI options

| Option | Description |
| --- | --- |
| `--config`, `-c CONFIG` | Path to `config.yml` (default: `config.yml`). |
| `--upgrade`, `-u` | Upgrade the account to a BOT account non-interactively. |
| `--debug`, `-d` | Enable debug logging (excluding `chess.engine`). |
| `--debug-engine` | Enable `chess.engine` UCI debug logging. |

### Interactive mode

In this mode the bot is controlled by commands entered into the console.

#### Start

To start the bot, type:

```bash
uv run botli
```

If installed via `pip`, you can also start it directly with `botli` or `python3 -m botli`.

The bot automatically accepts challenges matching the `challenge` section in `config.yml`.

To see all console commands, type:

```text
help
```

#### Matchmaking

To challenge other players with similar ratings, type:

```text
matchmaking
```

Adjust the `matchmaking` section in `config.yml` to configure how the bot challenges other players. Incoming challenges pause matchmaking.

> [!NOTE]
> Lichess enforces strict rate limits for bot-vs-bot games. Adjust `matchmaking.delay` according to the time control. The recommended formula is (values in seconds):
> ```python
> delay = 864 - 1.34 * initial_time - 91.76 * increment
> ```

To exit matchmaking mode, type:

```text
stop
```

#### Tournament

BotLi can participate in tournaments: it joins them automatically once started and withdraws when BotLi exits or the tournament ends. While participating, one game slot per tournament is reserved so tournament games are not blocked.

To join a tournament, type:

```text
tournament TOURNAMENT_ID [TEAM_ID] [PASSWORD]
```

`TOURNAMENT_ID` can be taken from the tournament URL. `TEAM_ID` (from the team page URL) and `PASSWORD` are optional.

To leave a tournament, type:

```text
leave [TOURNAMENT_ID]
```

If you are only in one tournament, `TOURNAMENT_ID` can be omitted.

#### Exiting

To exit the bot completely, type:

```text
quit
```

The bot waits until running games are finished before shutting down.

### Non-interactive mode

This mode is used automatically when BotLi is started without an interactive terminal, for example as a service. Startup commands are passed directly as arguments.

Commands consisting of multiple words must be quoted:

```bash
uv run botli matchmaking "tournament TOURNAMENT_ID" "create COUNT USERNAME"
```

#### Matchmaking

To let the bot challenge other bots in non-interactive mode, start it like this:

```bash
uv run botli matchmaking
```

> [!CAUTION]
> Lichess will rate limit your account if matchmaking runs too fast without an appropriate `delay`.

#### Tournament

To join a tournament in non-interactive mode, start it like this:

```bash
uv run botli "tournament TOURNAMENT_ID TEAM_ID PASSWORD"
```

You can also join multiple tournaments this way:

```bash
uv run botli "tournament TOURNAMENT_ID TEAM_ID PASSWORD" "tournament TOURNAMENT2_ID TEAM2_ID PASSWORD2"
```

### In-game chat commands

Players and spectators can send `!`-prefixed commands in the Lichess game chat (`!help [command]` lists them in-game):

- `!eval`, `!printeval`, `!quiet`, `!pv` (spectator chat only)
- `!challenge`, `!draw`, `!takeback`, `!variants`
- `!motor`, `!name`, `!cpu`, `!ram`, `!ping`

### Upgrade to Bot account

In interactive mode, BotLi asks whether to upgrade a regular account if necessary. In non-interactive mode, pass `--upgrade`:

```bash
uv run botli --upgrade
```

> [!WARNING]
> The account **cannot have played any game** before becoming a BOT account. The upgrade is **irreversible** — the account will only be able to play as a BOT.

### Running as a service

Example `systemd` unit file:

```ini
[Unit]
Description=BotLi
After=network-online.target
Wants=network-online.target

[Service]
Environment="PYTHONUNBUFFERED=1"
ExecStart=/home/ubuntu/.local/bin/uv run botli
WorkingDirectory=/home/ubuntu/BotLi
User=ubuntu
Group=ubuntu
Restart=on-failure
TimeoutStopSec=infinity
KillMode=mixed

[Install]
WantedBy=multi-user.target
```

To start directly in matchmaking mode, append `matchmaking` to `ExecStart`.

## Development

Install development dependencies (`pytest`, `pytest-asyncio`, `ruff`, `ty`):

```bash
uv sync --dev
```

Run tests, type checking, and linting:

```bash
uv run pytest -m "not integration"
uv run ty check --python-version 3.11
uv run ruff check
uv run ruff format --check --diff
```

To also run the optional integration tests against a real UCI engine, Polyglot book, or local tablebases, set any of `BOTLI_TEST_ENGINE`, `BOTLI_TEST_BOOK`, `BOTLI_TEST_SYZYGY_DIR`, `BOTLI_TEST_CHESSTB_DIR`, and `BOTLI_TEST_GAVIOTA_DIR` and run `uv run pytest -m integration`.

## Acknowledgements

Thanks to the Lichess team, especially T. Alexander Lystad and Thibault Duplessis for working with the LeelaChessZero team to get this API up. Thanks to [Niklas Fiekas](https://github.com/niklasf) and his [python-chess](https://github.com/niklasf/python-chess) library, which handles UCI engine communication, ChessTB/Syzygy/Gaviota endgame tablebase probing, Polyglot opening book reading, general chess logic and variant handling seamlessly. In addition, the idea of this bot is based on [lichess-bot-devs/lichess-bot](https://github.com/lichess-bot-devs/lichess-bot).

## License

**BotLi** is licensed under the AGPLv3 (or any later version at your option). Check out the [LICENSE file](/LICENSE) for the full text.
