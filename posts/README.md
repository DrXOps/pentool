# posts/ — материалы для публикации (маркетинг)

Черновики постов и статей для @pentool_pro и pentool.pro. Лежат в `posts/`, потому что
раздела статей на сайте (GitHub Pages) пока нет — это отдельная фронтенд-задача.
Публикация: только владелец/координатор (у маркетинга нет shell и сети).

## Telegram-посты

| Файл | Содержание | Статус |
|---|---|---|
| [2026-12-19-telegram-posts.md](2026-12-19-telegram-posts.md) | 3 поста: (a) прозрачный UI и настройка прозрачности, (b) перехват трафика в терминале, (c) MCP-сервер Pentool | draft — ждёт публикации владельцем |

Перед публикацией поста (a) убедиться, что настройка прозрачности попала в релиз пакета на PyPI
(в CHANGELOG 0.6.2 её ещё нет).

## Статьи (SEO-план `develop/marketing/seo-content-plan.md`)

| Slug | Тема (план) | Файл | Статус |
|---|---|---|---|
| B1 | Burp Suite: open-source альтернатива для терминала | [b1-burp-alternative-terminal.md](b1-burp-alternative-terminal.md) | draft |
| A1 | Как перехватить трафик через прокси в терминале | [a1-proxy-perehvat-terminal.md](a1-proxy-perehvat-terminal.md) | draft |

Статусы: `draft` → `ready` (вычитано, факты сверены) → `accepted` (одобрено владельцем к публикации).

### Планируемые статьи, на которые уже стоят ссылки

| Slug | Тема (план) | Статус |
|---|---|---|
| A2 | Repeater: повторить и изменить HTTP-запрос | planned |
| B2 | Burp Suite против OWASP ZAP: что выбрать в терминале | planned |
| C4 | Скан в CI/CD: headless-режим | planned |

Ссылки на эти файлы в статьях B1/A1 — относительные (`a2-...md`, `b2-...md`, `c4-...md`),
файлы создаются при написании соответствующих статей; до этого ссылки не резолвятся.

## Скриншоты

Используются из `docs/screens/` (относительный путь из статьи — `../docs/screens/...`):
`screen-proxy.png`, `screen-dashboard.png`, `screen-repeater.png`, `screen-intruder.png`,
`screen-scanner.png`, `screen-decoder.png`, `screen-intruder-detail.png`.
