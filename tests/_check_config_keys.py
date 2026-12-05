import asyncio
from pathlib import Path

import httpx
from wxbridge import WeixinAuth
from wxbridge.ilink_client import ILinkClient

from viper.wechat import (
    WECHAT_CONTEXT_KEY,
    WECHAT_TARGET_KEY,
    JsonFileStorage,
)


async def main() -> None:
    storage = JsonFileStorage(Path("state/wechat_bridge.json"))
    try:
        token = await WeixinAuth(storage).load_token()
        target = await storage.get(WECHAT_TARGET_KEY)
        context = await storage.get(WECHAT_CONTEXT_KEY)
        client = ILinkClient(bot_token=token[0], base_url=token[2])
        async with httpx.AsyncClient() as http:
            data = await client.getconfig(
                http,
                target or "",
                context or "",
            )
            print(sorted(data.keys()))
    finally:
        await storage.close()


asyncio.run(main())
