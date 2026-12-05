# ⚡ Pentool — AI-пентест прямо в терминале

> **Быстро, легко, без тормозов.** AI-ассистент ведёт пентест в терминале — подбирает
> правильные чеки, обходит WAF, находит скрытые эндпоинты. Без тяжёлых IDE и лагов.

[![PyPI version](https://img.shields.io/pypi/v/pentool)](https://pypi.org/project/pentool/)
[![Python versions](https://img.shields.io/pypi/pyversions/pentool)](https://pypi.org/project/pentool/)
[![CI](https://github.com/DrXOps/pentool/actions/workflows/tests.yml/badge.svg)](https://github.com/DrXOps/pentool/actions)
[![License](https://img.shields.io/github/license/DrXOps/pentool)](../../../LICENSE)
[![Downloads](https://img.shields.io/pypi/dm/pentool)](https://pypi.org/project/pentool/)

🌐 **Языки:** [English](../../../README.md) · [Русский](README.md) · [中文](../zh/README.md) · [हिन्दी](../hi/README.md)

---

**Pentool** — консольное приложение с текстовым интерфейсом (TUI) для пентестеров и специалистов по безопасности.  
Объединяет перехват трафика, сканирование уязвимостей, AI-помощника, автоматизированные атаки и анализ данных — всё в одном терминале.  
Быстро, удобно, прозрачно.

**Ваш AI на подхвате:** укажите URL один раз — Pentool включит прокси, сгенерирует
и импортирует доверенный CA-сертификат в headless-браузер, отправит первый запрос и
наполнит проект — можно сразу начинать аудит. Быстро, без лишней настройки.

**CI/CD без TUI:** `pentool --url https://example.com --headless --output result.json` —
готовый способ встраивать проверку безопасности в пайплайны.
См. [CI/CD гайд](CI_CD.md).

**Реальный трафик:** `pentool --url https://example.com` — открывает цель во встроенном
headless-браузере **через прокси**, чтобы настоящий
перехваченный трафик попал в HTTP History и Target.

> ⚠️ **Терминал: основным считается Kitty — в том числе на Windows через WSL.** Pentool — TUI на [Textual](https://github.com/Textualize/textual): нужны true color, мышь, широкие глифы и быстрая перерисовка. **Windows Terminal** и классические Linux-терминалы (GNOME Terminal, xterm, konsole) **не рекомендуются**: это терминалы предыдущего поколения — TUI может отображаться неправильно или требовать тонкой ручной настройки. Другие современные терминалы (WezTerm, Alacritty, Ghostty, iTerm2) допустимы, но второстепенны. Подробнее: [Terminal requirements](../../../README.md#terminal-requirements).

---

## ✨ Возможности

- **🌐 Прокси**  
  Перехватывайте и модифицируйте HTTP/HTTPS-трафик в реальном времени. Управляйте scope, применяйте правила Match & Replace, захватывайте WebSocket-сообщения.

- **🔄 Repeater**  
  Повторяйте запросы с любыми изменениями. Сохраняйте вкладки между сессиями, мгновенно переключайтесь между сценариями.

- **💥 Intruder**  
  Автоматизированные атаки с подстановкой данных. Четыре стратегии: Sniper, Battering Ram, Pitchfork, Cluster Bomb.  
  **Адаптивные лимиты** (PRO) подбирают число потоков и задержку под цель: рост до потолка, понижение на 429/задержке/ошибках, причина каждого шага видна в результатах.

- **🔍 Сканер**  
  Активный и пассивный анализ: SQLi, XSS, SSTI, LFI, RCE, SSRF, XXE, CORS, JWT-уязвимости и многое другое.  
  Контекстный подбор пейлоадов, WAF-байпас, time-based и boolean-blind техники.

- **🕷 Spider**  
  Автоматический краулинг: страницы, формы, API-эндпоинты, JS-файлы.  
  Поддерживается JavaScript-рендеринг (Lightpanda — быстрый и лёгкий, встроенный).

- **🎯 Target / Site Map**  
  Карта сайта на основе прокси-трафика, управление scope и фильтрация хостов прямо из интерфейса.

- **🔐 Decoder · Comparer · Sequencer**  
  - **Decoder** — 19 операций кодирования/декодирования/хэширования с поддержкой цепочек  
  - **Comparer** — side-by-side сравнение с подсветкой изменений  
  - **Sequencer** — анализ энтропии токенов (сессии, CSRF, JWT) с FIPS-тестами

- **🧩 Система плагинов**  
  Расширяйте функциональность без изменения ядра. PRO-плагины добавляют продвинутые сканеры, умные пейлоады и генераторы отчётов.

- **⚡ Асинхронное ядро**  
  Полностью async: тысячи одновременных соединений и сотни запросов в секунду.

- **📦 Установка одной командой**  
  `uv tool install pentool` — никакой сложной настройки. Работает на Linux, macOS, Windows (WSL).

- **🆓 Open Source + PRO-расширения**  
  Базовая версия полностью бесплатна и открыта. PRO-лицензия открывает эксклюзивные функции и поддерживает развитие проекта.

---

## 🚀 Быстрый старт

```bash
# Установка (рекомендуется)
uv tool install pentool

# Или через pip
# pip install pentool

# Активировать 14-дневный PRO-триал (разблокирует Scanner и другие PRO-функции)
# Выполните это ДО первого запуска TUI — если TUI уже открыт, перезапустите
# его после активации, чтобы он подхватил новую лицензию.
pentool license trial

# Запуск TUI
pentool

# Запуск прокси на нужном порту
pentool proxy start --port 8080

# Активное сканирование
pentool scan active --url https://example.com

# Проверка обновлений
pentool update --check
```

---

## 📸 Скриншоты

| Дашборд | Сканер |
|:---------:|:-------:|
| ![Dashboard](https://raw.githubusercontent.com/DrXOps/pentool/main/screens/dashboard.png) | ![Scanner](https://raw.githubusercontent.com/DrXOps/pentool/main/screens/scaner.png) |

| Прокси | Repeater |
|:-----:|:--------:|
| ![Proxy](https://raw.githubusercontent.com/DrXOps/pentool/main/screens/proxy.png) | ![Repeater](https://raw.githubusercontent.com/DrXOps/pentool/main/screens/repeater.png) |

| Intruder | Настройки |
|:--------:|:--------:|
| ![Intruder](https://raw.githubusercontent.com/DrXOps/pentool/main/screens/intruder.png) | ![Settings](https://raw.githubusercontent.com/DrXOps/pentool/main/screens/settings.png) |

---

## 📚 Документация

- [🚀 Первый запуск: сертификат и первый перехват](FIRST_RUN.md) — начните отсюда
- [Быстрый старт](QUICKSTART.md)
- [Руководство пользователя](USER_GUIDE.md)
- [Установка](INSTALLATION.md)
- [Разработка плагинов](PLUGIN_DEVELOPMENT.md)
- [Справочник по Plugin API](../../API_CONTRACTS.md)

Полная документация: **[pentool.pro](https://pentool.pro)**

---

## 🧪 Демо / тестовый режим

> **Pentool сейчас находится в публичном демо/бета-режиме.**  
> Все **бесплатные модули полностью функциональны**. PRO-функции активно разрабатываются — доступен **14-дневный триал**, чтобы оценить всё заранее.
> Подробнее: [что работает, а что нет](https://pentool.pro/ru/beta.html).

### 🎙 Для блогеров и авторов контента

Ведёте **блог по безопасности, YouTube-канал или Telegram-канал**?  
Напишите честный обзор и порекомендуйте Pentool своей аудитории — мы выдадим вам **постоянную PRO-лицензию совершенно бесплатно.**

Без минимального требования по подписчикам. Мы ценим качество, а не охват.  
→ Написать: **[@sudores](https://t.me/sudores)** в Telegram

---

## 💰 Поддержать проект

Pentool разрабатывается одним разработчиком в свободное время.  
Если он экономит вам часы на пентесте — рассмотрите возможность поддержать проект. Любой вклад напрямую финансирует новые функции, исправления и более быстрые релизы.

- ⭐ **[Звёздочка на GitHub](https://github.com/DrXOps/pentool)** — бесплатно, занимает 2 секунды, сильно помогает видимости
- 🔑 **PRO-лицензия** — получите ранний доступ и поддержите разработку → **[@sudores](https://t.me/sudores)**
- 💬 **Поделитесь** — расскажите коллеге, напишите обзор или упомяните Pentool в своих райтапах

> Разработка инструментов — одинокая работа. Звёздочка или доброе слово реально имеют значение. Спасибо. 🙏

---

## 🤝 Участие в разработке

Вклад в проект приветствуется!  
Пожалуйста, прочитайте [CONTRIBUTING.md](../../../CONTRIBUTING.md) перед созданием PR.

---

## 🙏 Благодарности

Особая благодарность:

- **[codeby.net](https://codeby.net/)** — за поддержку сообщества и обратную связь

---

## 📄 Лицензия

Распространяется под лицензией **AGPL-3.0**. Подробнее — в файле [LICENSE](../../../LICENSE).  
PRO-расширения доступны по коммерческой лицензии.

---

## 📬 Контакты

- **Сайт:** [pentool.pro](https://pentool.pro)
- **Telegram-канал:** [t.me/pentool_pro](https://t.me/pentool_pro)
- **Telegram:** [@sudores](https://t.me/sudores)
- **Email:** support@pentool.pro
- **Автор:** Анатолий Каштанов (DoctorX)

---

⭐ Если Pentool экономит твоё время — звёздочка на GitHub помогает проекту расти. Спасибо!