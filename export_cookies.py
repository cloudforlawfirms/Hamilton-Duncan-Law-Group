"""Save Clio session from a persistent Chromium profile to state.json."""
from playwright.sync_api import sync_playwright
import os
from dotenv import load_dotenv

load_dotenv()
USER_DATA_DIR = os.getenv("USER_DATA_DIR")

def export_cookies():
    """Launch profile, open Clio, wait briefly, write storage state for imports."""
    with sync_playwright() as p:
        # Open your normal profile
        browser = p.chromium.launch_persistent_context(USER_DATA_DIR, headless=False)
        page = browser.new_page()
        page.goto("https://ca.app.clio.com/nc#/")
        
        # Wait for you to be fully logged in, then save the state
        page.wait_for_timeout(5000) 
        browser.storage_state(path="state.json")
        print("Cookies saved to state.json!")
        browser.close()

if __name__ == "__main__":
    export_cookies()