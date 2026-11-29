"""End-to-end tests: a headless Chromium drives the application.

pytest-django's `live_server` serves the application on the test database and
Playwright opens it like a user would. Each test creates its own data with the
factories; nothing here reads the development database or the seed.

Run them with `make e2e`. They are kept out of `make test` because they are
slower than the rest of the suite.
"""

import datetime
import os
from dataclasses import dataclass
from decimal import Decimal

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import BrowserContext, Page
from pytest_django.live_server_helper import LiveServer

from core.apps.accounts.models import Profession, User
from core.apps.accounts.tests.factories import LessonYearFactory, ProfessionFactory
from core.apps.students.models import Student
from core.apps.students.services import plan_assign
from core.apps.students.tests.factories import PlanFactory, StudentFactory

# Playwright's sync API keeps an event loop running in the test thread. Django
# takes that for an async context and refuses the ORM calls of the factories,
# which are plain synchronous code.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

# A missing element should fail the test quickly, not after Playwright's
# default thirty seconds.
ACTION_TIMEOUT_MS = 5_000


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args: dict[str, object]) -> dict[str, object]:
    """The browser of a user in French-speaking Switzerland."""
    return {
        **browser_context_args,
        "locale": "fr-CH",
        "timezone_id": "Europe/Zurich",
    }


@dataclass(frozen=True)
class App:
    """The application as one signed-in or anonymous browser sees it."""

    page: Page
    context: BrowserContext
    base_url: str

    def open(self, path: str) -> Page:
        self.page.goto(self.base_url + path)
        return self.page

    def sign_in(self, user: User) -> None:
        """Sign in without the form: the session cookie of a test client."""
        client = Client()
        client.force_login(user)
        session_cookie = client.cookies[settings.SESSION_COOKIE_NAME]
        self.context.add_cookies(
            [
                {
                    "name": settings.SESSION_COOKIE_NAME,
                    "value": session_cookie.value,
                    "url": self.base_url,
                }
            ]
        )

    def sign_out(self) -> None:
        self.context.clear_cookies()


@pytest.fixture
def app(live_server: LiveServer, page: Page, context: BrowserContext) -> App:
    page.set_default_timeout(ACTION_TIMEOUT_MS)
    return App(page=page, context=context, base_url=live_server.url)


@pytest.fixture
def profession(live_server: LiveServer) -> Profession:
    """An activity with the 2026-2027 lesson year (September to July)."""
    profession = ProfessionFactory.create()
    LessonYearFactory.create(profession=profession)
    return profession


@pytest.fixture
def signed_in(app: App, profession: Profession) -> App:
    """A browser signed in as the owner of `profession`."""
    app.sign_in(profession.user)
    return app


def student_with_monthly_plan(
    *,
    profession: Profession,
    first_name: str = "[TEST] Alice",
    price: Decimal = Decimal("280.00"),
) -> Student:
    """A student on a monthly plan since September 2026, with the eleven
    expected payments of the 2026-2027 lesson year."""
    student = StudentFactory.create(profession=profession, first_name=first_name)
    plan = PlanFactory.create(profession=profession, price=price)
    plan_assign(plan=plan, starts_on=datetime.date(2026, 9, 1), student=student)
    return student


def mark_page(page: Page) -> None:
    """Leave a mark that a full page load would erase."""
    page.evaluate("window.loadedOnce = true")


def is_page_marked(page: Page) -> bool:
    """Whether the page is still the one marked: nothing reloaded it."""
    return bool(page.evaluate("window.loadedOnce === true"))


def disable_browser_validation(page: Page, form_selector: str = "main form") -> None:
    """Let the next submit of a form through without the browser's own checks.

    The browser refuses some values before sending them (an amount off the
    5-centime grid, for instance); this reaches the server-side rule.
    """
    page.locator(form_selector).first.evaluate("form => { form.noValidate = true; }")
