"""Session helper: DONE rows for the Intruder/SiteMap/Dashboard fixes."""

from __future__ import annotations

from pathlib import Path

PATH = Path("/mnt/d/PROJECTS/pentool/develop/DONE.md")
rows = [
    "| 2026-11-29 | Интрудер: автомарк больше не маркирует `Host` (и прочие "
    "инфраструктурные заголовки — `Content-Length`, `Transfer-Encoding`, `Connection`, "
    "`Accept-Encoding`): шаблон `Host: §example.com§` был запросом к несуществующему хосту | "
    "`test_intruder_auto_mark_headers.py` (5) | — |",
    "| 2026-11-29 | Интрудер: в меню Payloads полные подписи (`Remove`, `Clear`, `Generate` "
    "вместо `Rem`/`Clr`/`Gen`); кнопка `Smart` всегда видна — при выключенном ИИ она "
    "неактивна с подсказкой «Settings → AI», а не исчезает | `test_intruder_ai_visibility.py` | — |",
    "| 2026-11-29 | SiteMap пополняется и без смонтированного Target-экрана: захваченные "
    "запросы идут в `TargetAPI` проекта (дебаунс-сохранение 2 с), экран читает ту же БД при "
    "монтировании | `test_sitemap_without_target.py` (3) | — |",
    "| 2026-11-29 | Дашборд показывает живое состояние прокси (`_proxy.is_running`) вместо "
    "последнего push-а, который терялся, пока экран был размонтирован; `on_show` перечитывает "
    "состояние | `test_dashboard_proxy_state.py` (3) | — |",
]
text = PATH.read_text(encoding="utf-8")
if not text.endswith("\n"):
    text += "\n"
PATH.write_text(text + "\n".join(rows) + "\n", encoding="utf-8")
print("rows appended:", len(rows))
