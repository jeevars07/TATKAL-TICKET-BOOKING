"""Phase 1 check: confirms Python, Flask, SQLite and Playwright all work."""
import sqlite3
import sys
from importlib.metadata import version

from playwright.sync_api import sync_playwright


def main():
    print("Python     :", sys.version.split()[0])
    print("Flask      :", version("flask"))
    print("Playwright :", version("playwright"))
    print("SQLite     :", sqlite3.sqlite_version)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto("data:text/html,<title>Setup OK</title><h1>Hello</h1>")
        print("Browser    : Chromium launched, page title =", page.title())
        browser.close()

    print("\nAll checks passed. Environment is ready.")


if __name__ == "__main__":
    main()