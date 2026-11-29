import re

import pytest
from playwright.sync_api import expect

from core.apps.accounts.tests.factories import ProfessionFactory, UserFactory
from core.apps.students.tests.factories import StudentFactory

# The password every `UserFactory` account gets.
FACTORY_PASSWORD = "password"

SIDEBAR_PAGES = (
    "Tableau de bord",
    "Élèves",
    "Payeurs",
    "Formules",
    "Comptabilité",
    "Dépenses",
    "Import bancaire",
    "Statistiques",
    "Compte d'exploitation",
    "Aide",
)


def test_user_signs_in_with_the_form_then_signs_out(app, profession):
    page = app.open("/")
    expect(page).to_have_url(re.compile(r"/accounts/login/"))

    page.get_by_label("Nom d'utilisateur").fill(profession.user.username)
    page.get_by_label("Mot de passe").fill(FACTORY_PASSWORD)
    page.get_by_role("button", name="Se connecter").click()

    expect(page).to_have_url(app.base_url + "/")
    expect(page.get_by_role("heading", name="Tableau de bord")).to_be_visible()

    page.locator(".app-topbar__account").click()
    page.get_by_role("button", name="Déconnexion").click()

    expect(page).to_have_url(re.compile(r"/accounts/login/"))
    app.open("/students/")
    expect(page).to_have_url(re.compile(r"/accounts/login/"))


def test_a_wrong_password_keeps_the_user_out(app, profession):
    page = app.open("/accounts/login/")

    page.get_by_label("Nom d'utilisateur").fill(profession.user.username)
    page.get_by_label("Mot de passe").fill("not-the-password")
    page.get_by_role("button", name="Se connecter").click()

    expect(page).to_have_url(re.compile(r"/accounts/login/"))
    expect(page.locator(".alert-danger")).to_be_visible()


def test_a_user_never_sees_another_users_students(app, profession):
    own_student = StudentFactory.create(
        profession=profession, first_name="[TEST] Alice"
    )
    foreign_student = StudentFactory.create(first_name="[TEST] Intrus")
    app.sign_in(profession.user)

    page = app.open("/students/")
    expect(page.get_by_text("[TEST] Alice")).to_be_visible()
    expect(page.get_by_text("[TEST] Intrus")).to_have_count(0)

    response = page.goto(f"{app.base_url}/students/{foreign_student.pk}/")
    assert response is not None
    assert response.status == 404
    response = page.goto(f"{app.base_url}/students/{own_student.pk}/")
    assert response is not None
    assert response.status == 200


def test_an_account_without_activity_cannot_open_the_business_pages(app):
    user = UserFactory.create()
    app.sign_in(user)

    response = app.page.goto(app.base_url + "/students/")

    assert response is not None
    assert response.status == 403


@pytest.mark.parametrize("link_name", SIDEBAR_PAGES)
def test_every_sidebar_page_opens_without_error(signed_in, link_name):
    page = signed_in.open("/")

    with page.expect_navigation() as navigation:
        page.locator(".app-sidebar, nav").get_by_role(
            "link", name=link_name, exact=True
        ).first.click()

    response = navigation.value
    assert response is not None
    assert response.status == 200
    expect(page.locator("h1")).to_be_visible()


def test_two_users_keep_separate_sessions(app, profession):
    other_profession = ProfessionFactory.create(name="Cours de chant")
    StudentFactory.create(profession=profession, first_name="[TEST] Alice")
    StudentFactory.create(profession=other_profession, first_name="[TEST] Bruno")

    app.sign_in(profession.user)
    page = app.open("/students/")
    expect(page.get_by_text("[TEST] Alice")).to_be_visible()

    app.sign_out()
    app.sign_in(other_profession.user)
    page = app.open("/students/")
    expect(page.get_by_text("[TEST] Bruno")).to_be_visible()
    expect(page.get_by_text("[TEST] Alice")).to_have_count(0)
