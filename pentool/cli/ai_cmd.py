"""CLI commands for managing the AI assistant and local ML backend."""

from __future__ import annotations

import asyncio
import sys

import click
from pentool.core.config import get_config


@click.group()
def ai() -> None:
    """AI assistant: install, launch, manage."""


@ai.command("setup")
@click.option("--force", is_flag=True, default=False, help="Reinstall even if already present.")
def ai_setup(force: bool) -> None:
    """Install the LLM model and prepare the local ML backend."""
    from pentool.services.ai.factory import AI_MODELS_DIR, ai_setup_required, get_model_size_mb, install_ai_components

    if not force and not ai_setup_required():
        click.echo("AI-компоненты уже установлены. Используй --force для переустановки.")
        return

    click.echo(f"Установка AI-помощника (модель ~{get_model_size_mb()} MB)...")
    click.echo("Модель будет загружена в " + str(AI_MODELS_DIR))
    click.echo()
    click.echo("⚠️  Для ML-бэкенда нужен пакет pentool-ml: pip install pentool-ml")
    click.echo("⚠️  Это займёт некоторое время в зависимости от скорости интернета.")
    click.echo()

    if not click.confirm("Продолжить установку?"):
        click.echo("Установка отменена.")
        return

    cfg = get_config()

    async def _run() -> bool:
        def progress(msg: str) -> None:
            click.echo(f"  {msg}")

        return await install_ai_components(cfg, progress_cb=progress)

    try:
        success = asyncio.run(_run())
        if success:
            click.echo()
            click.echo("✅ AI-помощник установлен!")
            click.echo()
            click.echo("Теперь можно:")
            click.echo("  pentool ai status   — проверить статус")
            click.echo("  pentool ai start    — запустить ML-бэкенд")
            click.echo("  pentool             — запустить TUI и включить AI в настройках")
        else:
            click.echo("❌ Ошибка при установке.", err=True)
            sys.exit(1)
    except KeyboardInterrupt:
        click.echo("\nУстановка прервана.")
        sys.exit(1)


@ai.command("status")
def ai_status() -> None:
    """Show the AI assistant and ML backend status."""
    from pentool.services.ai.factory import AI_MODELS_DIR
    from pentool.services.ai.gateway import get_gateway

    cfg = get_config()
    model_exists = AI_MODELS_DIR.exists() and any(AI_MODELS_DIR.iterdir())
    state = get_gateway(cfg).state()

    click.echo("🔮 AI-помощник")
    click.echo(f"  Статус:     {'✅ Включён' if cfg.ai_enabled else '❌ Отключён'}")
    click.echo(f"  ML-бэкенд:  {state.get('backend', 'none')}")
    click.echo(f"  Модель:     {'установлена' if model_exists else 'не установлена'}")
    if cfg.ai_model_path:
        click.echo(f"  Путь:       {cfg.ai_model_path}")
    click.echo(f"  Порт:       {cfg.ai_port or 'auto (свободный порт)'}")
    if state.get("reason"):
        click.echo(f"  Детали:     {state['reason']}")
    click.echo()
    if not model_exists:
        click.echo("  💡 Установи: pentool ai setup")


@ai.command("start")
def ai_start() -> None:
    """Start the ML backend (if not already running)."""
    cfg = get_config()
    if not cfg.ai_enabled:
        click.echo("AI-помощник отключён. Включи в настройках или используй pentool ai setup.")
        return

    from pentool.services.ai.factory import get_ai

    backend = get_ai(cfg)
    if backend is None:
        click.echo(
            "Не удалось создать AI-бэкенд. Проверь установку модели и ML-бэкенда (pip install pentool-ml).",
            err=True,
        )
        sys.exit(1)

    if hasattr(backend, "start"):

        async def _start() -> bool:
            return await backend.start()

        ok = asyncio.run(_start())
        if ok:
            click.echo("✅ ML-бэкенд запущен.")
        else:
            click.echo("❌ Не удалось запустить ML-бэкенд.", err=True)
            sys.exit(1)
    else:
        click.echo("Текущий бэкенд не поддерживает ручной запуск.")


@ai.command("stop")
def ai_stop() -> None:
    """Stop the ML backend."""
    click.echo("ML-бэкенд будет остановлен при выходе из pentool.")


@ai.command("remove")
@click.confirmation_option(prompt="Remove the LLM model and ML-backend files?")
def ai_remove() -> None:
    """Remove the LLM model files."""
    import shutil

    from pentool.services.ai.factory import AI_MODELS_DIR

    cfg = get_config()
    cfg.ai_enabled = False
    cfg.ai_model_path = ""

    if AI_MODELS_DIR.exists():
        shutil.rmtree(AI_MODELS_DIR)
        click.echo(f"  Удалено: {AI_MODELS_DIR}")

    click.echo("✅ AI-компоненты удалены.")
