import httpx

class HttpClient:
    def __init__(self):
        self.client = httpx.AsyncClient()

    async def get(self, url: str):
        return await self.client.get(url)

    async def post(self, url: str, data: dict):
        return await self.client.post(url, data=data)
 