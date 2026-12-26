# Twitter / X Analytics Web App (Python + Flask + Playwright)

A local Python web app that accepts an X/Twitter username or profile URL, opens [TweetHunter Metrics Calculator](https://tweethunter.io/metrics-calculator) using headless Chromium via Playwright, extracts the metrics, and displays them in an interactive dashboard.

## Setup

1. Create and activate a virtual environment (recommended):
   ```bash
   python -m venv .venv
   source .venv/bin/activate   # On Windows: .venv\Scripts\activate
   ```

2. Install Python dependencies and Chromium for Playwright:
   ```bash
   pip install -r requirements.txt
   playwright install chromium
   ```

3. Run the server:
   ```bash
   python app.py
   ```

4. Open `http://127.0.0.1:5000` in your browser.

## Modes

- **Live Fetch (default):** Uses Playwright to navigate to `https://tweethunter.io/metrics-calculator`, enter the username, click **Analyze Profile**, and parse the displayed metrics (Total/Avg/Median Views, Views-to-Followers Ratio, Total/Avg/Median Engagements, Engagements-to-Followers Ratio, and Engagement Rate).
- **Demo Mode:** Set `DEMO_MODE=1` before running `python app.py` (or toggle Demo Mode in the UI) to test the dashboard immediately with simulated data without hitting TweetHunter.
- **Manual Paste / Edit:** Paste metrics copied directly from TweetHunter if a profile triggers rate-limiting or anti-bot checks.

## Important Notes

- Third-party sites like TweetHunter may cache results for 24 hours, rate-limit automated requests, trigger anti-bot verification, or update their HTML structure. If a live fetch fails, check the returned message, wait briefly, or use the official X API for production workloads.
