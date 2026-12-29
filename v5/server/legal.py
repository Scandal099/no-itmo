"""Юридические документы (по точным шаблонам платёжного провайдера), контакты поддержки и публичные тарифы NO ITMO v4."""

from __future__ import annotations

import html
import os
from typing import Any

from .db import (
    BYOK_PLAN_ENABLED,
    PACK_PLAN_CODES,
    PLANS,
    SUBSCRIPTION_PLAN_CODES,
    apply_discount_to_plan,
    get_active_seasonal_sale,
)

EFFECTIVE_DATE = "19.12.2026"


def get_support_config() -> dict[str, str]:
    bot_user = os.getenv("TELEGRAM_BOT_USERNAME", "no_itmo_bot").strip().lstrip("@") or "no_itmo_bot"
    sup_user = os.getenv("SUPPORT_TG_USERNAME", "miniscandal").strip().lstrip("@") or "miniscandal"
    sup_email = os.getenv("SUPPORT_EMAIL", "").strip()
    pub_url = os.getenv("PUBLIC_API_URL", "https://no-itmo-scandal099.waw0.amvera.tech").strip().rstrip("/")
    return {
        "brand": "NO ITMO",
        "date": EFFECTIVE_DATE,
        "bot_username": bot_user,
        "bot_url": f"https://t.me/{bot_user}",
        "support_username": sup_user,
        "support_url": f"https://t.me/{sup_user}",
        "support_email": sup_email,
        "public_url": pub_url,
        "privacy_url": f"{pub_url}/privacy",
        "terms_url": f"{pub_url}/terms",
        "tariffs_url": f"{pub_url}/tariffs",
        "webapp_url": f"{pub_url}/app",
    }


def _service_label(cfg: dict[str, str]) -> str:
    return f"NO ITMO (@{cfg['bot_username']}, {cfg['public_url']})"


def _page_shell(title: str, active: str, body_html: str, cfg: dict[str, str]) -> str:
    def _nav_cls(key: str) -> str:
        return "nav-link is-active" if active == key else "nav-link"

    email_part = (
        f' · <a href="mailto:{html.escape(cfg["support_email"])}">{html.escape(cfg["support_email"])}</a>'
        if cfg["support_email"]
        else ""
    )
    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)} — NO ITMO</title>
  <link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' fill='%23050505'/%3E%3Crect x='2' y='2' width='28' height='28' fill='none' stroke='%23f5f5f5' stroke-width='2'/%3E%3Cpath d='M8 22V10h3l5 7v-7h3v12h-3l-5-7v7H8zm14-12h2v12h-2V10z' fill='%23f5f5f5'/%3E%3C/svg%3E">
  <style>
    :root {{
      --bg: #050505;
      --surface: #0c0c0c;
      --border: #2a2a2a;
      --border-strong: #f5f5f5;
      --ink: #f5f5f5;
      --muted: #b0b0b0;
      --dim: #9a9a9a;
    }}
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0;
      padding: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: "IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      font-size: 15px;
      line-height: 1.62;
      -webkit-font-smoothing: antialiased;
    }}
    a {{ color: var(--ink); text-underline-offset: 3px; }}
    .wrap {{
      max-width: 820px;
      margin: 0 auto;
      padding: 24px 18px 56px;
    }}
    .topbar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 14px 16px;
      border: 1px solid var(--border);
      background: var(--surface);
      margin-bottom: 22px;
    }}
    .brand {{
      font-family: "JetBrains Mono", Consolas, monospace;
      font-weight: 700;
      font-size: 16px;
      letter-spacing: 0.08em;
      text-decoration: none;
    }}
    .brand span {{
      color: var(--dim);
      font-weight: 400;
      font-size: 12px;
      margin-left: 8px;
    }}
    .nav {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }}
    .nav-link {{
      text-decoration: none;
      font-family: "JetBrains Mono", Consolas, monospace;
      font-size: 12px;
      padding: 6px 10px;
      border: 1px solid var(--border);
      color: var(--muted);
    }}
    .nav-link:hover, .nav-link.is-active {{
      border-color: var(--border-strong);
      color: var(--bg);
      background: var(--ink);
    }}
    .card {{
      border: 1px solid var(--border);
      background: var(--surface);
      padding: 24px 22px;
    }}
    h1 {{
      margin: 0 0 8px;
      font-size: 24px;
      line-height: 1.25;
      letter-spacing: -0.01em;
    }}
    h2 {{
      margin: 24px 0 10px;
      font-size: 17px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 6px;
    }}
    .date-tag {{
      font-family: "JetBrains Mono", Consolas, monospace;
      font-size: 12px;
      color: var(--muted);
      margin: 0 0 18px;
      padding: 6px 10px;
      border-left: 2px solid var(--ink);
      background: #121212;
      display: inline-block;
    }}
    p {{ margin: 0 0 12px; color: #e6e6e6; }}
    ul.doc-list {{ margin: 0 0 14px; padding-left: 20px; color: #e6e6e6; }}
    ul.doc-list li {{ margin-bottom: 6px; }}
    .plan-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
      gap: 12px;
      margin: 14px 0 22px;
    }}
    .plan-card {{
      border: 1px solid var(--border);
      padding: 14px;
      background: #080808;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      gap: 8px;
    }}
    .plan-head {{
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: 8px;
    }}
    .plan-title {{ font-weight: 700; font-size: 15px; }}
    .plan-price {{
      font-family: "JetBrains Mono", Consolas, monospace;
      font-weight: 700;
      font-size: 16px;
      white-space: nowrap;
    }}
    .plan-meta {{ font-size: 13px; color: var(--muted); }}
    .btn-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 16px;
    }}
    .btn {{
      display: inline-block;
      text-decoration: none;
      font-family: "JetBrains Mono", Consolas, monospace;
      font-size: 13px;
      font-weight: 600;
      padding: 10px 16px;
      border: 1px solid var(--ink);
      background: var(--ink);
      color: var(--bg);
      cursor: pointer;
    }}
    .btn:hover {{ opacity: 0.88; }}
    .btn:disabled {{ opacity: 0.5; cursor: wait; }}
    .btn-block {{ display: block; width: 100%; text-align: center; }}
    .btn-outline {{
      background: transparent;
      color: var(--ink);
      border-color: var(--border-strong);
    }}
    .plan-buy-btn {{
      margin-top: 6px;
      width: 100%;
      padding: 9px 12px;
      font-size: 12.5px;
    }}
    dialog.checkout-modal {{
      background: var(--surface);
      color: var(--ink);
      border: 1px solid var(--border-strong);
      padding: 0;
      max-width: 440px;
      width: calc(100% - 28px);
    }}
    dialog.checkout-modal::backdrop {{
      background: rgba(0, 0, 0, 0.78);
    }}
    .modal-inner {{
      padding: 20px;
      display: flex;
      flex-direction: column;
      gap: 14px;
    }}
    .modal-head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 10px;
    }}
    .modal-eyebrow {{
      font-family: "JetBrains Mono", Consolas, monospace;
      font-size: 11px;
      letter-spacing: 0.08em;
      color: var(--muted);
    }}
    .modal-close {{
      background: transparent;
      color: var(--ink);
      border: 1px solid var(--border);
      width: 28px;
      height: 28px;
      font-size: 16px;
      line-height: 1;
      cursor: pointer;
    }}
    .modal-price {{
      font-family: "JetBrains Mono", Consolas, monospace;
      font-size: 26px;
      font-weight: 700;
      line-height: 1.1;
    }}
    .pay-method-box {{
      border: 1px solid var(--border-strong);
      background: #080808;
      padding: 12px 14px;
      display: flex;
      align-items: center;
      gap: 10px;
      font-size: 14px;
    }}
    .pay-radio-dot {{
      width: 14px;
      height: 14px;
      border: 2px solid var(--ink);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
    }}
    .pay-radio-dot::after {{
      content: "";
      width: 6px;
      height: 6px;
      background: var(--ink);
    }}
    .stub-alert {{
      border: 1px solid var(--border-strong);
      border-left: 3px solid var(--ink);
      background: #121212;
      padding: 12px 14px;
      font-size: 13.5px;
      line-height: 1.5;
    }}
    .modal-input-wrap {{
      display: flex;
      flex-direction: column;
      gap: 6px;
    }}
    .modal-input-label {{
      font-family: "JetBrains Mono", Consolas, monospace;
      font-size: 11.5px;
      color: var(--muted);
    }}
    .modal-input {{
      width: 100%;
      padding: 10px 12px;
      background: #080808;
      border: 1px solid var(--border);
      color: var(--ink);
      font-family: "JetBrains Mono", Consolas, monospace;
      font-size: 13.5px;
      outline: none;
    }}
    .modal-input:focus {{
      border-color: var(--border-strong);
    }}
    .modal-legal-note {{
      font-size: 12px;
      color: var(--dim);
      line-height: 1.45;
    }}
    .support-box {{
      margin-top: 22px;
      padding: 14px 16px;
      border: 1px solid var(--border);
      background: #080808;
      font-size: 14px;
    }}
    footer {{
      margin-top: 26px;
      padding-top: 14px;
      border-top: 1px solid var(--border);
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      gap: 10px;
      font-family: "JetBrains Mono", Consolas, monospace;
      font-size: 12px;
      color: var(--dim);
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <header class="topbar">
      <a class="brand" href="/">NO ITMO<span>v5 // 1-BIT</span></a>
      <nav class="nav" aria-label="Навигация">
        <a class="{_nav_cls('tariffs')}" href="/tariffs">Тарифы</a>
        <a class="{_nav_cls('terms')}" href="/terms">Соглашение</a>
        <a class="{_nav_cls('privacy')}" href="/privacy">Конфиденциальность</a>
        <a class="nav-link" href="{html.escape(cfg['support_url'])}" target="_blank" rel="noopener">Поддержка</a>
      </nav>
    </header>
    <main class="card">
      {body_html}
      <div class="support-box">
        <strong>Контакты службы поддержки NO ITMO:</strong><br>
        Telegram: <a href="{html.escape(cfg['support_url'])}" target="_blank" rel="noopener">@{html.escape(cfg['support_username'])}</a>{email_part}<br>
        Официальный бот (тикет-система и личный кабинет): <a href="{html.escape(cfg['bot_url'])}" target="_blank" rel="noopener">@{html.escape(cfg['bot_username'])}</a>
      </div>
    </main>
    <footer>
      <span>NO ITMO · maked by scandal099</span>
      <span><a href="/terms">Пользовательское соглашение</a> · <a href="/privacy">Политика конфиденциальности</a></span>
    </footer>
  </div>
</body>
</html>"""


def render_privacy_html(cfg: dict[str, str] | None = None) -> str:
    """Точный текст шаблона Политики конфиденциальности (без изменения формулировок)."""
    c = cfg or get_support_config()
    svc = html.escape(_service_label(c))
    date_s = html.escape(c["date"])
    sup = html.escape(c["support_username"])
    sup_url = html.escape(c["support_url"])
    email_s = f", e-mail: {html.escape(c['support_email'])}" if c["support_email"] else ""
    body = f"""
      <h1>Политика конфиденциальности</h1>
      <div class="date-tag">Дата актуализации: {date_s}</div>

      <p>Политика конфиденциальности регулирует сбор, использование и защиту информации пользователей сервиса. Собираются идентификаторы аккаунта, техническая информация и история взаимодействий. Данные используются для обеспечения работы сервиса, связи с пользователем и анализа. Передача информации третьим лицам возможна только в законодательно установленных случаях или с согласия пользователя. Хранение данных осуществляется в течение необходимого срока, их защита — в разумных пределах. Пользователь самостоятельно несёт ответственность за риски, связанные с передачей данных. Администрация вправе вносить изменения в Политику без уведомления — согласие считается принятым при дальнейшем использовании сервиса.</p>

      <p><strong>1. Общие положения</strong></p>
      <p>1.1. Настоящая Политика конфиденциальности (далее — «Политика») регулирует порядок обработки и защиты информации, которую Пользователь передаёт при использовании сервиса <strong>{svc}</strong> (далее — «Сервис»).</p>
      <p>1.2. Используя Сервис, Пользователь подтверждает своё согласие с условиями Политики. Если Пользователь не согласен с условиями — он обязан прекратить использование Сервиса.</p>

      <p><strong>2. Сбор информации</strong></p>
      <p>2.1. Сервис может собирать следующие типы данных:</p>
      <ul class="doc-list">
        <li>идентификаторы аккаунта (логин, ID, никнейм и т.п.);</li>
        <li>техническую информацию (IP-адрес, данные о браузере, устройстве и операционной системе);</li>
        <li>историю взаимодействий с Сервисом.</li>
      </ul>
      <p>2.2. Сервис не требует от Пользователя предоставления паспортных данных, документов, фотографий или другой личной информации, кроме минимально необходимой для работы.</p>

      <p><strong>3. Использование информации</strong></p>
      <p>3.1. Сервис может использовать полученную информацию исключительно для:</p>
      <ul class="doc-list">
        <li>обеспечения работы функционала;</li>
        <li>связи с Пользователем (в том числе для уведомлений и поддержки);</li>
        <li>анализа и улучшения работы Сервиса.</li>
      </ul>

      <p><strong>4. Передача информации третьим лицам</strong></p>
      <p>4.1. Администрация не передаёт полученные данные третьим лицам, за исключением случаев:</p>
      <ul class="doc-list">
        <li>если это требуется по закону;</li>
        <li>если это необходимо для исполнения обязательств перед Пользователем (например, при работе с платёжными системами);</li>
        <li>если Пользователь сам дал на это согласие.</li>
      </ul>

      <p><strong>5. Хранение и защита данных</strong></p>
      <p>5.1. Данные хранятся в течение срока, необходимого для достижения целей обработки.</p>
      <p>5.2. Администрация принимает разумные меры для защиты данных, но не гарантирует абсолютную безопасность информации при передаче через интернет.</p>

      <p><strong>6. Отказ от ответственности</strong></p>
      <p>6.1. Пользователь понимает и соглашается, что передача информации через интернет всегда сопряжена с рисками.</p>
      <p>6.2. Администрация не несёт ответственности за утрату, кражу или раскрытие данных, если это произошло по вине третьих лиц или самого Пользователя.</p>

      <p><strong>7. Изменения в Политике</strong></p>
      <p>7.1. Администрация вправе изменять условия Политики без предварительного уведомления.</p>
      <p>7.2. Продолжение использования Сервиса после внесения изменений означает согласие Пользователя с новой редакцией Политики.</p>

      <p><strong>Контакты по вопросам конфиденциальности:</strong> служба поддержки в боте @{html.escape(c['bot_username'])} или напрямую <a href="{sup_url}" target="_blank" rel="noopener">@{sup}</a>{email_s}.</p>
    """
    return _page_shell("Политика конфиденциальности", "privacy", body, c)


def render_terms_html(cfg: dict[str, str] | None = None) -> str:
    """Точный текст шаблона Пользовательского соглашения (заполнены только название, дата, п. 2.1 и контакты)."""
    c = cfg or get_support_config()
    svc = html.escape(_service_label(c))
    date_s = html.escape(c["date"])
    bot_u = html.escape(c["bot_username"])
    sup = html.escape(c["support_username"])
    sup_url = html.escape(c["support_url"])
    email_s = f", e-mail: {html.escape(c['support_email'])}" if c["support_email"] else ""
    byok_terms_part = (
        " либо бессрочный доступ «Свой API · Навсегда» (2500 ₽), открывающий подключение собственного API-ключа пользователя и доступ к прокси-хосту Сервиса"
        if BYOK_PLAN_ENABLED
        else ""
    )
    body = f"""
      <h1>Пользовательское соглашение</h1>
      <div class="date-tag">Дата актуализации: {date_s}</div>

      <p><strong>1. Общие положения</strong></p>
      <p>1.1. Настоящее Пользовательское соглашение (далее — <strong>«Соглашение»</strong>) регулирует порядок использования онлайн-сервиса <strong>{svc}</strong> (далее — <strong>«Сервис»</strong>), предоставляемого Администрацией.</p>
      <p>1.2. Используя Сервис, включая запуск бота, регистрацию, оплату услуг или получение доступа к материалам, Пользователь подтверждает, что полностью ознакомился с условиями настоящего Соглашения и принимает их в полном объёме.</p>
      <p>1.3. В случае несогласия с условиями Соглашения Пользователь обязан прекратить использование Сервиса.</p>

      <p><strong>2. Характер услуг и цифровых товаров</strong></p>
      <p>2.1. После оплаты Пользователь получает электронный лицензионный ключ доступа (либо автоматическое пополнение баланса на действующий ключ) к программному AI-ассистенту для обучения, разбора и справочного анализа учебных материалов <strong>NO ITMO</strong> в соответствии с выбранным тарифом: подписки на 30 дней («Старт» — 100 AI-запросов за 250 ₽; «Оптимум» — 220 AI-запросов за 500 ₽; «Pro Ultra» — 500 AI-запросов за 1500 ₽) или поштучные пакеты AI-запросов сроком 180 дней (50 запросов за 199 ₽, 100 запросов за 349 ₽, 250 запросов за 749 ₽, 10 Ultra-запросов за 390 ₽){byok_terms_part}. Доступ активируется автоматически после подтверждения оплаты (привязка до 2 устройств).</p>
      <p>2.2. Материалы, предоставляемые через Сервис, могут включать:</p>
      <ul class="doc-list">
        <li>информацию из открытых источников;</li>
        <li>авторские материалы Администрации и/или третьих лиц;</li>
        <li>аналитические обзоры, подборки, рекомендации, структурированные данные.</li>
      </ul>
      <p>2.3. Пользователь осознаёт и соглашается, что ценность цифровых товаров и услуг Сервиса заключается <strong>в систематизации, анализе, форме подачи, сопровождении, поддержке и обновлениях</strong>, а не в эксклюзивности отдельных фрагментов информации.</p>
      <p>2.4. Сервис не заявляет и не гарантирует уникальность, исключительность или недоступность отдельных элементов материалов вне Сервиса.</p>

      <p><strong>3. Отказ от гарантий и ответственности</strong></p>
      <p>3.1. Сервис предоставляется на условиях <strong>«AS IS» («как есть»)</strong>.</p>
      <p>3.2. Администрация не гарантирует:</p>
      <ul class="doc-list">
        <li>соответствие Сервиса ожиданиям Пользователя;</li>
        <li>достижение каких-либо финансовых, коммерческих, профессиональных или иных результатов;</li>
        <li>бесперебойную и безошибочную работу Сервиса.</li>
      </ul>
      <p>3.3. Администрация не несёт ответственности за:</p>
      <ul class="doc-list">
        <li>любые прямые или косвенные убытки, включая упущенную выгоду;</li>
        <li>последствия применения Пользователем полученных материалов;</li>
        <li>действия или бездействие третьих лиц;</li>
        <li>временные технические сбои и ограничения доступа.</li>
      </ul>
      <p>3.4. Все решения о применении материалов, рекомендаций и услуг принимаются Пользователем <strong>самостоятельно и на его риск</strong>.</p>

      <p><strong>4. Законность использования</strong></p>
      <p>4.1. Сервис не предназначен для поощрения, организации или содействия противоправной деятельности.</p>
      <p>4.2. Пользователь обязуется использовать Сервис исключительно в рамках применимого законодательства и правил третьих сторон.</p>
      <p>4.3. Ответственность за законность использования материалов и услуг Сервиса полностью возлагается на Пользователя.</p>

      <p><strong>5. Интеллектуальная собственность</strong></p>
      <p>5.1. Все материалы, размещённые в Сервисе, охраняются законодательством об интеллектуальной собственности.</p>
      <p>5.2. Пользователю запрещается копировать, распространять, перепродавать, передавать третьим лицам или иным образом использовать материалы Сервиса без разрешения правообладателя.</p>
      <p>5.3. Нарушение прав интеллектуальной собственности может повлечь ограничение доступа к Сервису без компенсации.</p>

      <p><strong>6. Ограничение доступа</strong></p>
      <p>6.1. Администрация вправе приостановить или ограничить доступ Пользователя к Сервису в случае:</p>
      <ul class="doc-list">
        <li>нарушения условий настоящего Соглашения;</li>
        <li>выявления злоупотреблений;</li>
        <li>требований законодательства или платёжных провайдеров.</li>
      </ul>
      <p>6.2. Ограничение доступа не освобождает Пользователя от обязательств, возникших ранее.</p>
      <p>6.3. Администрация оставляет за собой право отказывать в обслуживании Пользователям, чьи действия могут создавать повышенные риски для Сервиса, платёжных провайдеров или третьих лиц.</p>

      <p><strong>7. Платежи и возвраты</strong></p>
      <p>7.1. Оплата услуг и цифровых товаров производится на условиях, указанных в Сервисе до момента оплаты.</p>
      <p>7.2. В связи с нематериальным характером цифровых товаров и услуг, <strong>возврат денежных средств после предоставления доступа не осуществляется</strong>, за исключением случаев, указанных ниже.</p>
      <p>7.3. Возврат средств возможен только если:</p>
      <ul class="doc-list">
        <li>услуга не была оказана по технической вине Сервиса;</li>
        <li>доступ к цифровому товару фактически не был предоставлен.</li>
      </ul>
      <p>7.4. Для рассмотрения вопроса о возврате Пользователь обязан обратиться в службу поддержки в течение <strong>24 часов</strong> с момента оплаты.</p>
      <p>7.5. Решение о возврате принимается Администрацией индивидуально.</p>
      <p>7.6. Пользователь подтверждает, что обязуется <strong>не инициировать возврат платежа (chargeback)</strong> через платёжные системы без предварительного обращения в службу поддержки Сервиса.</p>

      <p><strong>8. Конфиденциальность</strong></p>
      <p>8.1. Администрация может собирать минимально необходимые технические данные для обеспечения работы Сервиса.</p>
      <p>8.2. Администрация принимает разумные меры для защиты данных, однако не гарантирует абсолютную безопасность передаваемой информации.</p>

      <p><strong>9. Изменение условий</strong></p>
      <p>9.1. Администрация вправе вносить изменения в настоящее Соглашение.</p>
      <p>9.2. Актуальная версия Соглашения публикуется в Сервисе.</p>
      <p>9.3. Продолжение использования Сервиса означает согласие Пользователя с обновлёнными условиями.</p>

      <p><strong>10. Контактная информация</strong></p>
      <p>10.1. По всем вопросам Пользователь может обратиться в службу поддержки через форму в самом боте @{bot_u} (раздел «Поддержка» / тикет-система) либо напрямую в Telegram: <a href="{sup_url}" target="_blank" rel="noopener">@{sup}</a>{email_s}.</p>

      <p><strong>Используя Сервис (в том числе запуская бота и/или вводя команду /start), Пользователь подтверждает, что ознакомлен с настоящим Соглашением и принимает его условия в полном объёме.</strong></p>
    """
    return _page_shell("Пользовательское соглашение", "terms", body, c)


def _plan_card_html(code: str, spec: dict[str, Any]) -> str:
    ultra = int(spec.get("ultra_credits", 0))
    total = int(spec["credits"]) + int(spec["pro_credits"]) + ultra
    if code == "byok":
        desc = (
            "Бессрочный доступ к режиму «Свой API» + наш РФ-хост прокси без VPN (до 2 ПК), "
            f"инструкция по подключению и бонус {spec['credits']} Fast + {spec['pro_credits']} Pro запросов."
        )
    elif code == "pack_ultra":
        desc = f"+{ultra} Ultra AI-разборов (Gemini 4 Carbon), срок действия {spec['days']} дней."
    else:
        u_txt = f" + {ultra} Ultra" if ultra > 0 else ""
        desc = f"{total} AI-разборов ({spec['credits']} Fast + {spec['pro_credits']} Pro{u_txt}), срок {spec['days']} дн., до {spec['max_devices']} ПК."
    eff = apply_discount_to_plan(code, spec, None)
    price_rub = int(eff["price_rub"])
    has_sale = int(eff["total_saved_rub"]) > 0
    price_html = (
        f'<span class="plan-price"><s style="opacity:.52;font-size:.78em;margin-right:6px;">{int(eff["orig_price_rub"])} ₽</s>'
        f'{price_rub} ₽ <span style="display:inline-block;padding:1px 6px;font-size:11px;background:#080808;color:#fafafa;vertical-align:middle;">-{int(eff["discount_pct"])}%</span></span>'
        if has_sale
        else f'<span class="plan-price">{price_rub} ₽</span>'
    )
    return (
        '<div class="plan-card">'
        f'<div class="plan-head"><span class="plan-title">{html.escape(spec["title"])}</span>'
        f'{price_html}</div>'
        f'<div class="plan-meta">{html.escape(desc)}</div>'
        f'<div class="plan-meta">Способы оплаты: СБП ({price_rub} ₽) · ${eff["price_usdt"]:g} USDT · {int(eff["price_stars"])} ★ Stars</div>'
        f'<button type="button" class="btn plan-buy-btn" '
        f'data-buy-plan="{html.escape(code)}" '
        f'data-buy-title="{html.escape(spec["title"])}" '
        f'data-buy-desc="{html.escape(desc)}" '
        f'data-buy-price="{price_rub}">'
        f'Купить · {price_rub} ₽ (СБП)</button>'
        "</div>"
    )


def render_tariffs_html(cfg: dict[str, str] | None = None) -> str:
    """Публичная витрина актуальных тарифов, полного пути оплаты СБП, документов и контактов для проверки банком."""
    c = cfg or get_support_config()
    subs_cards = "".join(_plan_card_html(code, PLANS[code]) for code in SUBSCRIPTION_PLAN_CODES)
    pack_cards = "".join(_plan_card_html(code, PLANS[code]) for code in PACK_PLAN_CODES)
    byok_section = (
        f"\n      <h2>Бессрочный тариф</h2>\n      <div class=\"plan-grid\">{_plan_card_html('byok', PLANS['byok'])}</div>\n"
        if BYOK_PLAN_ENABLED
        else ""
    )
    sale = get_active_seasonal_sale()
    sale_banner = (
        f'<div style="border:2px solid #080808;background:#080808;color:#fafafa;padding:12px 14px;margin:14px 0 18px;'
        f'font-family:JetBrains Mono,Consolas,monospace;font-size:13px;font-weight:700;letter-spacing:.6px;">'
        f'НОВОГОДНИЕ СКИДКИ -{sale["pct"]}% ({html.escape(sale["until_label"].upper())}) · ЦЕНЫ УЖЕ СНИЖЕНЫ НА ВСЕ ТАРИФЫ</div>'
        if sale
        else ""
    )
    body = f"""
      <h1>NO ITMO — AI-ассистент для обучения и анализа материалов</h1>
      <div class="date-tag">Актуальные тарифы на {html.escape(c['date'])}</div>
      {sale_banner}
      <p>
        <strong>NO ITMO</strong> — настольное приложение и Telegram-сервис с AI-разбором учебных задач,
        кода, формул и проверкой по ГОСТам. Выберите тариф ниже для оформления через <strong>СБП</strong> — после оплаты доступ
        (электронный ключ и баланс запросов) активируется автоматически в боте
        <a href="{html.escape(c['bot_url'])}" target="_blank" rel="noopener">@{html.escape(c['bot_username'])}</a>.
      </p>

      <h2>Подписки на 30 дней</h2>
      <div class="plan-grid">{subs_cards}</div>

      <h2>Поштучные пакеты запросов (срок 180 дней)</h2>
      <div class="plan-grid">{pack_cards}</div>
      {byok_section}

      <div class="btn-row">
        <a class="btn" href="{html.escape(c['bot_url'])}" target="_blank" rel="noopener">Открыть Telegram-бот @{html.escape(c['bot_username'])} →</a>
        <a class="btn btn-outline" href="/terms">Пользовательское соглашение</a>
        <a class="btn btn-outline" href="/privacy">Политика конфиденциальности</a>
      </div>

      <dialog id="sbp-checkout-dialog" class="checkout-modal" aria-labelledby="chk-title">
        <div class="modal-inner">
          <div class="modal-head">
            <span class="modal-eyebrow">ОФОРМЛЕНИЕ ЗАКАЗА · СБП</span>
            <button type="button" class="modal-close" id="chk-close" aria-label="Закрыть">×</button>
          </div>
          <div>
            <div id="chk-title" style="font-weight:700;font-size:17px;margin-bottom:6px;">—</div>
            <div id="chk-desc" class="plan-meta"></div>
          </div>
          <div class="modal-price" id="chk-price">0 ₽</div>
          <div class="pay-method-box">
            <span class="pay-radio-dot" aria-hidden="true"></span>
            <div>
              <strong>СБП (Система быстрых платежей)</strong><br>
              <span class="plan-meta">QR-код или переход в мобильное приложение банка</span>
            </div>
          </div>
          <div class="modal-input-wrap">
            <label class="modal-input-label" for="chk-tg-user">Telegram @username (для автовыдачи доступа в @{html.escape(c['bot_username'])})</label>
            <input type="text" id="chk-tg-user" class="modal-input" placeholder="@username" autocomplete="off">
          </div>
          <div id="chk-stub" class="stub-alert" hidden></div>
          <button type="button" class="btn btn-block" id="chk-pay-btn">Оплатить через СБП</button>
          <div class="modal-legal-note">
            Нажимая «Оплатить», вы соглашаетесь с
            <a href="/terms">Пользовательским соглашением</a> и
            <a href="/privacy">Политикой конфиденциальности</a>.
          </div>
        </div>
      </dialog>
      <script>
        (function() {{
          var dlg = document.getElementById("sbp-checkout-dialog");
          var titleEl = document.getElementById("chk-title");
          var descEl = document.getElementById("chk-desc");
          var priceEl = document.getElementById("chk-price");
          var payBtn = document.getElementById("chk-pay-btn");
          var stubEl = document.getElementById("chk-stub");
          var closeBtn = document.getElementById("chk-close");
          var tgUserEl = document.getElementById("chk-tg-user");
          var currentPlan = "";
          var currentPrice = 0;

          document.querySelectorAll("[data-buy-plan]").forEach(function(btn) {{
            btn.addEventListener("click", function() {{
              currentPlan = btn.getAttribute("data-buy-plan") || "";
              currentPrice = Number(btn.getAttribute("data-buy-price") || "0");
              titleEl.textContent = btn.getAttribute("data-buy-title") || "";
              descEl.textContent = btn.getAttribute("data-buy-desc") || "";
              priceEl.textContent = currentPrice + " ₽";
              payBtn.textContent = "Оплатить " + currentPrice + " ₽ (СБП)";
              payBtn.disabled = false;
              stubEl.hidden = true;
              stubEl.textContent = "";
              if (dlg && typeof dlg.showModal === "function") dlg.showModal();
            }});
          }});

          if (closeBtn) closeBtn.addEventListener("click", function() {{ dlg.close(); }});
          if (dlg) {{
            dlg.addEventListener("click", function(e) {{
              if (e.target === dlg) dlg.close();
            }});
          }}

          if (payBtn) {{
            payBtn.addEventListener("click", async function() {{
              if (!currentPlan) return;
              payBtn.disabled = true;
              payBtn.textContent = "Подготовка оплаты СБП…";
              try {{
                var tgU = tgUserEl ? (tgUserEl.value || "").trim() : "";
                var resp = await fetch("/v1/checkout/sbp", {{
                  method: "POST",
                  headers: {{ "Content-Type": "application/json" }},
                  body: JSON.stringify({{ plan: currentPlan, tg_username: tgU }})
                }});
                var data = await resp.json();
                if (!resp.ok) throw new Error(data.detail || "Ошибка оформления заказа");
                if (data.pay_url && !data.stub) {{
                  window.location.href = data.pay_url;
                  return;
                }}
                stubEl.textContent = "";
                var stTitle = document.createElement("strong");
                stTitle.textContent = "⏳ Оплата через СБП временно недоступна";
                var stMsg = document.createElement("div");
                stMsg.style.marginTop = "4px";
                stMsg.textContent = data.message || "Платёжная система проходит подключение. Реальная транзакция не выполняется.";
                stubEl.appendChild(stTitle);
                stubEl.appendChild(stMsg);
                stubEl.hidden = false;
              }} catch (err) {{
                stubEl.textContent = "";
                var erTitle = document.createElement("strong");
                erTitle.textContent = "⏳ Оплата через СБП временно недоступна";
                var erMsg = document.createElement("div");
                erMsg.style.marginTop = "4px";
                erMsg.textContent = err && err.message ? err.message : "Попробуйте позже.";
                stubEl.appendChild(erTitle);
                stubEl.appendChild(erMsg);
                stubEl.hidden = false;
              }} finally {{
                payBtn.disabled = false;
                payBtn.textContent = "Оплатить " + currentPrice + " ₽ (СБП)";
              }}
            }});
          }}
        }})();
      </script>
    """
    return _page_shell("Тарифы и информация о сервисе", "tariffs", body, c)
