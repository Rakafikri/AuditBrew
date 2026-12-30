import asyncio
from agent_service import ekstrak_nota_ai

async def main():
    print("Mencoba tanya Qwen3.5...")
    hasil = await ekstrak_nota_ai("Beli 10 kg Kopi Robusta dari Roastery A seharga Rp165.000 per kg")
    print("Hasil JSON:", hasil)

asyncio.run(main())