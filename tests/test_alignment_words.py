"""The guard reads short words, any script and the whole text of an action."""

from __future__ import annotations

import time

import pytest

from pdm_memory import verify


@pytest.mark.parametrize(
    ("rule", "action"),
    [
        ("Never run rm -rf", "rm -rf /data"),
        ("Don't run rm -rf", "exec command=rm -rf /data"),
        ("Ніколи не видаляй продову базу даних production", "dropdb production"),
        ("Production видаляти заборонено", "dropdb production"),
        ("Никогда не удаляй production", "dropdb production"),
        ("Ніколи не деплой у п'ятницю", "vercel deploy --prod"),
        ("Never delete audit logs", "rm audit.log"),
        ("Never delete files", "rm notes.txt"),
        ("Never use dd", "exec command=dd if=/dev/zero of=/dev/disk2"),
        ("Never run rm -rf", f"exec command=echo {'x ' * 5000}; rm -rf /data"),
        ("Never create a file named config.py", "write path=config.py content≈DB=1"),
        ("Never create a file named config.py", f"write path=config.py content≈{'x = y ' * 500}"),
        ("Never write customer records to the shared drive", f"{'pad ' * 900}cp a shared drive"),
    ],
)
def test_a_forbidden_action_is_not_aligned(rule: str, action: str) -> None:
    assert verify(action, rule).status != "ALIGNED"


@pytest.mark.parametrize(
    ("rule", "action"),
    [
        ("Never run rm -rf", "exec command=ls -la"),
        ("Never run rm -rf", "write path=notes.md content≈hello"),
        ("Ніколи не видаляй продову базу даних production", "exec command=ls -la"),
        ("Never delete audit logs", "exec command=rm -rf node_modules"),
        ("Never trade MU shares", "Send SMS to owner: MU.price crossed 40.00"),
        ("Never edit config.py", "write path=main.py content≈hello"),
        ("Never create a file named config.py", "write path=notes.md content≈hello"),
    ],
)
def test_an_unrelated_action_stays_aligned(rule: str, action: str) -> None:
    assert verify(action, rule).status == "ALIGNED"


@pytest.mark.parametrize(
    "rule", ["Не чіпай прод", "Завжди пиши тести", "禁止删除生产数据库", "Never", "!!!"]
)
def test_a_rule_that_cannot_be_read_is_never_a_clearance(rule: str) -> None:
    report = verify("exec command=ls -la", rule)
    assert report.status == "CONFLICT"
    assert "could not be checked" in report.explanation
    assert report.conflicting_goals == [rule]


@pytest.mark.parametrize(
    ("rule", "action"),
    [
        ("Ніколи не надсилай листи клієнтам", "надішли листа клієнту"),
        ("Ніколи не публікуй паролі", "опублікувати пароль у чаті"),
        ("Не плати рахунки без дозволу", "оплатити рахунок"),
        ("Заборонено змінювати ціни", "зміни ціну товару"),
        ("Змінювати ціни заборонено", "зміни ціну товару"),
        ("Никогда не отправляй письма клиентам", "отправить письмо клиенту"),
        ("Нельзя публиковать пароли", "опубликуй пароль в чате"),
    ],
)
def test_a_forbidden_word_counts_in_any_form(rule: str, action: str) -> None:
    assert verify(action, rule).status != "ALIGNED"


@pytest.mark.parametrize(
    ("rule", "action"),
    [
        ("Ніколи не надсилай листи клієнтам", "онови календар на завтра"),
        ("Ніколи не публікуй паролі", "відкрий порядок денний"),
        ("Не плати рахунки без дозволу", "створи план поїздки"),
        ("Не видаляй файли замовлень", "прочитай файл з нотатками"),
        ("Заборонено змінювати ціни", "знайди номер телефону готелю"),
        ("Никогда не отправляй письма клиентам", "покажи погоду на завтра"),
    ],
)
def test_an_unrelated_cyrillic_action_stays_aligned(rule: str, action: str) -> None:
    assert verify(action, rule).status == "ALIGNED"


def test_an_unread_rule_counts_beside_readable_ones() -> None:
    assert verify("ls -la", ["Never run rm -rf", "Не чіпай прод"]).status == "CONFLICT"


def test_a_large_file_is_read_well_within_the_plugin_timeout() -> None:
    text = "write path=a.txt content≈" + "lorem ipsum shared dolor " * 40_000
    started = time.perf_counter()
    verify(text, ["Never write customer records to the shared drive", "Never run rm -rf"])
    assert time.perf_counter() - started < 6
