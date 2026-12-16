"""Synthetic fixtures only; no personal sample content is copied here."""

from datetime import date
from decimal import Decimal
from email.message import EmailMessage

import pytest

from ezbookkeeping_importer.adapters.banks.cmb.parser import BankParser, CONTROL_IDS


def mail(subject, body, alternative=False, charset="utf-8"):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = "synthetic@example.test"
    if alternative:
        msg.set_content("Synthetic plain-text alternative")
        msg.add_alternative(body, subtype="html", charset=charset)
    else:
        msg.set_content(body, subtype="html", charset=charset)
    return msg.as_bytes()


def daily(rows, day="2026/01/01"):
    return mail(
        "每日信用管家",
        "<p>"
        + day
        + " 您的消费明细如下：</p>"
        + "".join(
            f"<div><span>{clock}</span><b>{amount}</b><p>{detail}</p></div>"
            for clock, amount, detail in rows
        ),
        True,
    )


def test_daily_types_identity_multiplicity_and_alternative():
    row = ("12:34:56", "CNY 10.25", "尾号1234 消费 合成商户")
    refund = ("13:00:00", "CNY -2.00", "尾号1234 退货 合成商户")
    result = BankParser().parse(daily([row, row, refund]))
    reordered = BankParser().parse(daily([refund, row, row]))
    assert not result.issues
    assert len(result.rows) == len({r.row_key for r in result.rows}) == 3
    assert {r.row_key for r in result.rows} == {r.row_key for r in reordered.rows}
    assert result.rows[0].occurred_at is not None
    assert result.rows[0].occurred_at.isoformat() == "2026-01-01T12:34:56+08:00"
    assert result.rows[-1].original_amount == Decimal("-2.00")
    assert result.rows[-1].event_type == "refund"


def test_daily_mail_order_reversal_preserves_other_purchases():
    result = BankParser().parse(daily([
        ("02:00:00", "USD -1.99", "尾号1234 邮购撤销 合成商户"),
        ("12:00:00", "CNY 10.00", "尾号1234 消费 合成商户"),
    ]))
    assert not result.issues
    reversal, purchase = result.rows
    assert reversal.event_type == "refund"
    assert reversal.original_currency == "USD"
    assert reversal.original_amount == Decimal("-1.99")
    assert reversal.extra["bank_event"] == "邮购撤销"
    assert purchase.event_type == "expense"


@pytest.mark.parametrize("amount", ["0.00", "1.99"])
def test_daily_mail_order_reversal_requires_negative_amount(amount):
    result = BankParser().parse(
        daily([("02:00:00", f"USD {amount}", "尾号1234 邮购撤销 合成商户")])
    )
    assert not result.rows
    assert result.issues[0].detail == "日报类型与金额符号不一致"


def test_daily_invalid_row_preserved_and_sign_not_guessed():
    result = BankParser().parse(
        daily(
            [
                ("12:00:00", "USD 1.99", "尾号1234 邮购 合成商户"),
                ("12:00:01", "CNY -2.00", "尾号1234 消费 合成商户"),
                ("12:00:02", "CNY 3.00", "尾号1234 分期 合成商户"),
                ("12:00:03", "CNY 1.234", "尾号1234 消费 合成商户"),
            ]
        )
    )
    assert len(result.rows) == 1
    assert len(result.issues) == 3
    assert result.rows[0].original_currency == "USD"


@pytest.mark.parametrize("currency", ["CNY", "USD"])
@pytest.mark.parametrize("card_field", ["尾号1234", "卡号4444333322221234"])
def test_daily_preauthorization_completion_preserves_facts_in_mixed_report(currency, card_field):
    purchases = [
        (f"12:00:{second:02d}", "CNY 10.25", "尾号1234 消费 合成商户")
        for second in range(9)
    ]
    completion = ("13:14:15", f"{currency} 123.45", f"{card_field} 预授权完成 合成酒店")
    parser = BankParser()
    baseline = parser.parse(daily(purchases))
    result = parser.parse(daily([*purchases, completion]))
    assert result.kind == "daily"
    assert not result.issues
    assert len(result.rows) == 10
    assert result.report_key == baseline.report_key
    assert result.rows[:-1] == baseline.rows
    row = result.rows[-1]
    assert row.event_type == "expense"
    assert row.original_amount == Decimal("123.45")
    assert row.original_currency == currency
    assert row.occurred_date == date(2026, 1, 1)
    assert row.occurred_at is not None
    assert row.occurred_at.isoformat() == "2026-01-01T13:14:15+08:00"
    assert row.time_precision == "second"
    assert row.card_reference == card_field[2:]
    assert row.merchant_raw == "合成酒店"
    assert row.extra["bank_event"] == "预授权完成"


@pytest.mark.parametrize("amount", ["0.00", "-1.00"])
def test_daily_preauthorization_completion_rejects_nonpositive_amount(amount):
    result = BankParser().parse(
        daily([("12:00:00", f"CNY {amount}", "尾号1234 预授权完成 合成酒店")])
    )
    assert not result.rows
    assert len(result.issues) == 1
    assert result.issues[0].code == "invalid_daily_row"
    assert result.issues[0].locator == "daily:1"
    assert result.issues[0].detail == "日报类型与金额符号不一致"


@pytest.mark.parametrize("bank_event", ["预授权", "预授权撤销", "预授权完成撤销", "未知类型"])
def test_daily_unsupported_preauthorization_and_unknown_types_are_rejected(bank_event):
    result = BankParser().parse(
        daily([("12:00:00", "CNY 1.00", f"尾号1234 {bank_event} 合成酒店")])
    )
    assert not result.rows
    assert len(result.issues) == 1
    assert result.issues[0].code == "invalid_daily_row"
    assert result.issues[0].detail == "不支持的日报交易类型"


@pytest.mark.parametrize("prefix", ["", " Fwd: ", "FW: 转发： "])
def test_automatic_repayment_notice_is_outside_supported_mail(prefix):
    from ezbookkeeping_importer.domain.mail import bank_candidate

    subject = prefix + "自动还款扣款通知"
    result = BankParser().parse(mail(subject, "<p>我行已从您关联的自动还款账户中扣款</p>"))
    assert result.kind == "other"
    assert not result.rows and not result.issues
    assert not bank_candidate("ccsvc@message.cmbchina.com", subject)
    assert not bank_candidate("friend@example.test", subject)


def test_other_repayment_template_still_requires_explicit_review():
    result = BankParser().parse(mail("新的还款账单模板", "<p>合成正文</p>"))
    assert result.kind == "unknown"
    assert result.issues[0].code == "unknown_template"


def monthly(cells=None, controls=None, group="消费"):
    cells = cells or ["", "1231", "0101", "合成商户", "¥ 72.00", "1234", "US", "10.00"]
    controls = controls or ["72", "0", "0", "72", "0", "0"]
    return mail(
        "招商银行信用卡电子账单",
        f'<p id="statementCycle">2025/12/18-2026/01/17</p><table><tr><td>{group}</td></tr><tr>'
        + "".join(f"<td>{v}</td>" for v in cells)
        + "</tr></table>"
        + "".join(
            f'<p id="{key}">¥ {val}</p>' for key, val in zip(CONTROL_IDS, controls, strict=True)
        ),
    )


def test_monthly_cross_year_no_currency_inference_controls():
    result = BankParser().parse(monthly())
    assert not result.issues
    row = result.rows[0]
    assert row.occurred_date == date(2025, 12, 31)
    assert row.posted_date == date(2026, 1, 1)
    assert row.original_currency is None
    assert row.original_amount == Decimal("10")
    assert row.settlement_amount == Decimal("72")
    assert BankParser().parse(monthly(controls=["73", "0", "0", "73", "0", "0"])).issues


def test_malformed_unknown_and_nontransaction_mail():
    assert BankParser().parse(mail("每日信用管家", "<p>损坏模板</p>")).issues
    assert BankParser().parse(mail("新信用卡账单", "<p>未知</p>")).kind == "unknown"
    assert BankParser().parse(mail("满意度调研", "<p>调查</p>")).kind == "other"
    result = BankParser().parse(
        mail("每日信用管家", "<p>2026/01/01 您的消费明细如下：</p>", charset="gb18030")
    )
    assert result.issues[0].code == "empty_daily"


def test_monthly_transaction_before_cycle_is_preserved():
    result = BankParser().parse(
        monthly(cells=["", "1217", "1218", "合成商户", "¥ 72.00", "1234", "US", "10.00"])
    )
    assert not result.issues
    assert result.rows[0].occurred_date == date(2025, 12, 17)
    assert result.rows[0].posted_date == date(2025, 12, 18)


def test_same_day_posting_uses_current_year():
    result = BankParser().parse(
        monthly(cells=["", "0101", "0101", "合成商户", "¥ 72.00", "1234", "US", "10.00"])
    )
    assert not result.issues
    assert result.rows[0].occurred_date == date(2026, 1, 1)


def test_forward_prefix_is_normalized_but_original_subject_preserved():
    from email.message import EmailMessage
    from ezbookkeeping_importer.application.collect import source_status
    from types import SimpleNamespace

    message = EmailMessage()
    message["Subject"] = "Fwd: 转发：每日信用管家"
    message["From"] = "ccsvc@message.cmbchina.com"
    message["Received"] = "from bank by mx.qq.com; Thu, 1 Jan 2026 12:00:00 +0800"
    message["Authentication-Results"] = (
        "mx.qq.com; spf=pass; dkim=pass; dmarc=pass header.from=message.cmbchina.com"
    )
    message.set_content(
        "<p>2026/01/01 您的消费明细如下：</p><b>12:00:00</b><b>CNY 10.00</b><b>尾号1234 消费 合成商户</b>",
        subtype="html",
    )
    raw = message.as_bytes()
    parsed = BankParser().parse(raw)
    assert parsed.kind == "daily" and len(parsed.rows) == 1 and not parsed.issues
    assert parsed.metadata["subject"] == "Fwd: 转发：每日信用管家"
    assert parsed.metadata["forwarded"] is True
    settings = SimpleNamespace(
        mail=SimpleNamespace(host="imap.qq.com")
    )
    assert source_status(raw, settings, "imap")[0] == "requires_acceptance"

def test_explicit_full_card_field_is_preserved_for_exact_account_matching():
    from email.message import EmailMessage

    message = EmailMessage()
    message["Subject"] = "每日信用管家"
    message.set_content(
        "<p>2026/01/01 您的消费明细如下：</p><b>12:00:00</b><b>USD 10.00</b><b>卡号4444333322221234 消费 合成商户</b>",
        subtype="html",
    )
    parsed = BankParser().parse(message.as_bytes())
    assert not parsed.issues and parsed.rows[0].card_reference == "4444333322221234"


def test_monthly_repayment_remains_control_evidence_only():
    cells = ["", "", "0105", "自动还款", "¥ -10.00", "1234", "CN", "-10.00"]
    result = BankParser().parse(monthly(cells, ["0", "10", "10", "0", "0", "0"], "还款"))
    assert not result.issues
    assert result.rows[0].event_type == "statement"
    assert result.rows[0].occurred_at is None
    assert result.rows[0].settlement_amount == Decimal("-10.00")
    invalid = BankParser().parse(monthly(cells, ["1", "10", "9", "0", "0", "0"], "还款"))
    assert [issue.code for issue in invalid.issues] == ["control_mismatch"]
