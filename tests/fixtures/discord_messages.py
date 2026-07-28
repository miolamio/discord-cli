from __future__ import annotations

from copy import deepcopy


WALLET = "4BQ6ATUt26GFdiYQfht23iwfKyYD9D7XbL5ATqNGk3xK"
MINT = "C1rBBXwHPRHeBDhbwSrdGy9EMR9E1AntVg6dabKGpump"
SIGNATURE = (
    "3XckY9BCgkpQwkVc57QjDr14CXaC9xMGmem3CMhdwTE9m65yYC4m6qaW53gZQLrvj3wJ3DkURKQEb8j4ezv16QUB"
)
SIGNED_ATTACHMENT_URL = (
    "https://cdn.discordapp.com/attachments/1237650500921462864/"
    "1531494595219947690/image.png?ex=6a6a13bd&is=6a68c23d&hm=secret&format=webp"
)
CANONICAL_ATTACHMENT_URL = (
    "https://cdn.discordapp.com/attachments/1237650500921462864/"
    "1531494595219947690/image.png?format=webp"
)


def complete_message() -> dict:
    return deepcopy(
        {
            "id": "1531623756370284545",
            "channel_id": "1354605676093247588",
            "guild_id": "1237629347674853482",
            "author": {
                "id": "999",
                "username": "CircularAPP",
                "global_name": "Circular",
                "bot": True,
            },
            "content": "",
            "timestamp": "2026-07-28T11:25:00+00:00",
            "edited_timestamp": "2026-07-28T11:26:00+00:00",
            "type": 19,
            "flags": 0,
            "webhook_id": "888",
            "application_id": "777",
            "mentions": [{"id": "123", "username": "alice"}],
            "message_reference": {
                "message_id": "1531623000000000000",
                "channel_id": "1354605676093247588",
                "guild_id": "1237629347674853482",
            },
            "referenced_message": {
                "id": "1531623000000000000",
                "content": "previous question",
            },
            "embeds": [
                {
                    "title": "Profitable Arbitrage Detected",
                    "description": "Very nice catch!",
                    "url": f"https://circular.fi/tx/{SIGNATURE}",
                    "timestamp": "2026-07-28T11:25:00+00:00",
                    "author": {"name": "Circular", "url": "https://circular.fi"},
                    "footer": {"text": "Real-time Arbitrage Intelligence"},
                    "fields": [
                        {"name": "Net Gains", "value": "+0.026 SOL | $1.88 USD", "inline": True},
                        {
                            "name": "Wallets",
                            "value": f"[{WALLET[:5]}...{WALLET[-4:]}](https://circular.fi/address/{WALLET})",
                            "inline": True,
                        },
                        {
                            "name": "Path",
                            "value": f"[SOL](https://circular.fi/token/So11111111111111111111111111111111111111112) -> [Kittens](https://circular.fi/token/{MINT}) -> SOL",
                            "inline": False,
                        },
                        {"name": "Status", "value": "SWQOS", "inline": True},
                        {"name": "Fees", "value": "0.000005 SOL", "inline": True},
                    ],
                }
            ],
            "attachments": [
                {
                    "id": "1531494595219947690",
                    "filename": "image.png",
                    "description": "strategy screenshot",
                    "content_type": "image/png",
                    "size": 4242,
                    "url": SIGNED_ATTACHMENT_URL,
                    "proxy_url": SIGNED_ATTACHMENT_URL.replace(
                        "cdn.discordapp.com", "media.discordapp.net"
                    ),
                    "width": 2075,
                    "height": 885,
                    "ephemeral": False,
                }
            ],
            "components": [
                {
                    "type": 1,
                    "components": [
                        {"type": 2, "style": 5, "label": "Solscan", "url": f"https://solscan.io/tx/{SIGNATURE}"}
                    ],
                }
            ],
            "reactions": [
                {
                    "emoji": {"id": None, "name": "thumbsup", "animated": False},
                    "count": 3,
                    "count_details": {"normal": 3, "burst": 0},
                    "me": False,
                    "me_burst": False,
                    "burst_colors": [],
                }
            ],
        }
    )
