import unittest
from unittest.mock import patch

from src import main
from src.scrapers import google_flights_ui


class TestGoogleCollectionPause(unittest.TestCase):
    def test_direct_main_exits_before_any_collection_or_reporting(self):
        with patch.object(main, "init_db") as db, \
             patch.object(main, "local_feedback") as feedback, \
             patch.object(main, "search_google_flights") as search, \
             patch.object(main, "stage_email") as stage, \
             patch.object(main, "send_email_html") as send:
            main.main()
            for operation in (db, feedback, search, stage, send):
                operation.assert_not_called()

    def test_scraper_cannot_open_browser_directly(self):
        with patch.object(google_flights_ui, "sync_playwright") as browser, \
             patch.object(google_flights_ui, "DEBUG_DIR") as directory:
            with self.assertRaisesRegex(RuntimeError, "collection is paused"):
                google_flights_ui.search_google_flights([])
            browser.assert_not_called()
            directory.mkdir.assert_not_called()
