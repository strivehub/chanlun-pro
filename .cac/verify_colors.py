import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1600, "height": 900})
        # 登录流程：先访问 / 再 /login（密码为空自动登录）
        await page.goto("http://127.0.0.1:9900/", wait_until="domcontentloaded")
        await page.goto("http://127.0.0.1:9900/login", wait_until="domcontentloaded")
        await page.goto("http://127.0.0.1:9900/", wait_until="domcontentloaded")
        await page.wait_for_timeout(8000)
        await page.screenshot(path=".cac/verify_index_colors.png")
        await browser.close()

asyncio.run(main())
