from __future__ import annotations

import asyncio
import html
import logging
import sys
import time

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ChatMemberStatus, ChatType, ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    ChatPermissions,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
    MessageOriginChannel,
    User,
)

from config import Config, load_config
from storage import PendingStorage

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("welcome_bot")

# Системные аккаунты Telegram (автопересылка из канала, анонимный админ группы)
TELEGRAM_SERVICE_USER_IDS = {777000, 1087968824}
ADMIN_CACHE_TTL_SECONDS = 300

MUTE_PERMISSIONS = ChatPermissions(
    can_send_messages=False,
    can_send_audios=False,
    can_send_documents=False,
    can_send_photos=False,
    can_send_videos=False,
    can_send_video_notes=False,
    can_send_voice_notes=False,
    can_send_polls=False,
    can_send_other_messages=False,
    can_add_web_page_previews=False,
    can_change_info=False,
    can_invite_users=False,
    can_pin_messages=False,
    can_manage_topics=False,
)

# По документации Telegram Bot API: передача True для всех прав полностью снимает
# индивидуальные ограничения и возвращает права по умолчанию для участников группы.
UNMUTE_PERMISSIONS = ChatPermissions(
    can_send_messages=True,
    can_send_audios=True,
    can_send_documents=True,
    can_send_photos=True,
    can_send_videos=True,
    can_send_video_notes=True,
    can_send_voice_notes=True,
    can_send_polls=True,
    can_send_other_messages=True,
    can_add_web_page_previews=True,
    can_change_info=True,
    can_invite_users=True,
    can_pin_messages=True,
    can_manage_topics=True,
)

SUBSCRIBED_STATUSES = {
    ChatMemberStatus.MEMBER,
    ChatMemberStatus.ADMINISTRATOR,
    ChatMemberStatus.CREATOR,
}

ADMIN_STATUSES = {
    ChatMemberStatus.ADMINISTRATOR,
    ChatMemberStatus.CREATOR,
}


def is_new_member_join(event: ChatMemberUpdated) -> bool:
    """Возвращает True, если обычный пользователь только что вступил в чат."""
    old = event.old_chat_member
    new = event.new_chat_member

    if new.user.is_bot:
        return False

    was_member = old.status in {
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.CREATOR,
    } or (old.status == ChatMemberStatus.RESTRICTED and bool(getattr(old, "is_member", False)))

    is_regular_member = new.status == ChatMemberStatus.MEMBER
    return (not was_member) and is_regular_member


def is_member_left(event: ChatMemberUpdated) -> bool:
    """Возвращает True, если пользователь покинул чат или был удалён."""
    new = event.new_chat_member
    if new.user.is_bot:
        return False
    return new.status in {ChatMemberStatus.LEFT, ChatMemberStatus.KICKED}


def is_service_message(message: Message) -> bool:
    """Возвращает True для служебных сообщений (вход, выход, закреп и т.д.)."""
    return any(
        (
            message.new_chat_members,
            message.left_chat_member,
            message.pinned_message,
            message.new_chat_title,
            message.new_chat_photo,
            message.delete_chat_photo,
            message.group_chat_created,
            message.supergroup_chat_created,
            message.migrate_to_chat_id,
            message.migrate_from_chat_id,
        )
    )


def parse_start_chat_id(args: str | None) -> int | None:
    """Извлекает chat_id из deep-link вида chk_-1001234567890."""
    if not args:
        return None
    arg = args.strip()
    if arg.startswith("chk_"):
        raw_id = arg[4:]
        if raw_id.lstrip("-").isdigit():
            return int(raw_id)
    return None


def build_group_welcome_text(user: User, dm_sent: bool) -> str:
    name = html.escape(user.first_name or "друг")
    mention = f'<a href="tg://user?id={user.id}">{name}</a>'
    if dm_sent:
        return (
            f"{mention}, чтобы начать общение в этом чате необходимо подтвердить, что вы не робот.\n\n"
            "Мы отправили вам инструкцию в личные сообщения. Пожалуйста, нажми кнопку ниже, "
            "открой бота и подтверди подписку на канал. Пока проверка не пройдена, писать в чат нельзя."
        )
    return (
        f"{mention}, чтобы начать общение в этом чате необходимо подтвердить, что вы не робот.\n\n"
        "Мы не смогли написать вам в личные сообщения. Пожалуйста, нажми кнопку ниже, "
        "открой бота и запусти его. Для прохождения проверки потребуется подписаться на канал. "
        "Пока проверка не пройдена, писать в чат нельзя."
    )


def build_group_welcome_keyboard(bot_username: str, chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="ПОДТВЕРДИТЬ 👉",
                    url=f"https://t.me/{bot_username}?start=chk_{chat_id}",
                )
            ]
        ]
    )


def build_dm_prompt_text(user: User, chat_title: str, channel_url: str) -> str:
    name = html.escape(user.first_name or "друг")
    safe_title = html.escape(chat_title)
    safe_url = html.escape(channel_url, quote=True)
    return (
        f"Привет, {name}!\n\n"
        f"Ты вступил в «{safe_title}».\n"
        f'Чтобы подтвердить, что ты не бот, подпишись на <a href="{safe_url}">канал</a> '
        "и нажми «Проверить подписку».\n\n"
        "Если уже подписан — просто нажми проверку.\n"
        "Пока подписки нет, писать в чат нельзя."
    )


def build_dm_prompt_keyboard(channel_url: str, chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Подписаться на канал",
                    url=channel_url,
                )
            ],
            [
                InlineKeyboardButton(
                    text="Проверить подписку",
                    callback_data=f"verify:{chat_id}",
                )
            ],
        ]
    )


def build_verified_text(chat_title: str) -> str:
    safe_title = html.escape(chat_title)
    return f"Подписка есть. Доступ в «{safe_title}» открыт, можно писать."


async def is_user_subscribed(bot: Bot, channel_id: str | int, user_id: int) -> bool:
    member = await bot.get_chat_member(chat_id=channel_id, user_id=user_id)
    if member.status in SUBSCRIBED_STATUSES:
        return True
    if member.status == ChatMemberStatus.RESTRICTED and bool(getattr(member, "is_member", False)):
        return True
    return False


async def resolve_chat_title(
    bot: Bot,
    storage: PendingStorage,
    config: Config,
    chat_id: int,
    user_id: int,
) -> str:
    pending = storage.get(chat_id, user_id)
    if pending and pending.chat_title:
        return pending.chat_title
    try:
        chat = await bot.get_chat(chat_id)
        if chat.title:
            return chat.title
    except TelegramAPIError:
        pass
    return config.chat_title_fallback


async def mute_and_prompt_user(
    bot: Bot,
    storage: PendingStorage,
    config: Config,
    bot_username: str,
    chat_id: int,
    chat_title: str,
    user: User,
) -> bool:
    """Мутит пользователя в чате и отправляет приветствие с кнопкой «ПОДТВЕРДИТЬ 👉»."""
    try:
        await bot.restrict_chat_member(
            chat_id=chat_id,
            user_id=user.id,
            permissions=MUTE_PERMISSIONS,
        )
    except TelegramAPIError as exc:
        logger.error(
            "Не удалось ограничить user_id=%s в chat_id=%s. "
            "Убедитесь, что чат — супергруппа, а у бота есть право «Блокировка пользователей». Ошибка: %s",
            user.id,
            chat_id,
            exc,
        )
        return False

    dm_sent = False
    try:
        await bot.send_message(
            chat_id=user.id,
            text=build_dm_prompt_text(user, chat_title, config.channel_url),
            reply_markup=build_dm_prompt_keyboard(config.channel_url, chat_id),
            link_preview_options=LinkPreviewOptions(
                is_disabled=False,
                url=config.channel_url,
            ),
        )
        dm_sent = True
    except (TelegramForbiddenError, TelegramBadRequest):
        dm_sent = False
    except TelegramAPIError as exc:
        logger.warning("Ошибка отправки ЛС user_id=%s: %s", user.id, exc)
        dm_sent = False

    welcome_msg_id: int | None = None
    try:
        sent = await bot.send_message(
            chat_id=chat_id,
            text=build_group_welcome_text(user, dm_sent=dm_sent),
            reply_markup=build_group_welcome_keyboard(bot_username, chat_id),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        welcome_msg_id = sent.message_id
    except TelegramAPIError as exc:
        logger.error("Не удалось отправить приветствие в chat_id=%s: %s", chat_id, exc)

    old_msg_id = storage.upsert(
        chat_id=chat_id,
        user_id=user.id,
        welcome_message_id=welcome_msg_id,
        chat_title=chat_title,
    )
    if old_msg_id and old_msg_id != welcome_msg_id:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=old_msg_id)
        except TelegramAPIError:
            pass

    return True


async def complete_verification(
    bot: Bot,
    storage: PendingStorage,
    config: Config,
    chat_id: int,
    user_id: int,
) -> str:
    """Снимает ограничения с пользователя в чате, помечает проверенным и удаляет приветствие."""
    chat_title = await resolve_chat_title(bot, storage, config, chat_id, user_id)

    try:
        member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        if member.status not in ADMIN_STATUSES:
            await bot.restrict_chat_member(
                chat_id=chat_id,
                user_id=user_id,
                permissions=UNMUTE_PERMISSIONS,
            )
    except TelegramAPIError as exc:
        logger.error(
            "Не удалось снять ограничения с user_id=%s в chat_id=%s: %s",
            user_id,
            chat_id,
            exc,
        )
        raise

    storage.mark_verified(chat_id, user_id)
    pending = storage.pop(chat_id, user_id)
    if pending and pending.welcome_message_id:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=pending.welcome_message_id)
        except TelegramAPIError as exc:
            logger.warning(
                "Не удалось удалить приветственное сообщение %s в chat_id=%s: %s",
                pending.welcome_message_id,
                chat_id,
                exc,
            )

    logger.info("Пользователь user_id=%s подтвердил подписку для chat_id=%s", user_id, chat_id)
    return chat_title


def create_router(config: Config, storage: PendingStorage, bot_username: str) -> Router:
    router = Router()
    user_locks: dict[tuple[int, int], asyncio.Lock] = {}
    admin_cache: dict[tuple[int, int], tuple[bool, float]] = {}

    def get_user_lock(chat_id: int, user_id: int) -> asyncio.Lock:
        key = (chat_id, user_id)
        lock = user_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            user_locks[key] = lock
        return lock

    async def is_chat_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
        key = (chat_id, user_id)
        now = time.monotonic()
        cached = admin_cache.get(key)
        if cached and (now - cached[1]) < ADMIN_CACHE_TTL_SECONDS:
            return cached[0]
        try:
            member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
            is_admin = member.status in ADMIN_STATUSES
        except TelegramAPIError:
            is_admin = False
        admin_cache[key] = (is_admin, now)
        return is_admin

    @router.chat_member()
    async def on_chat_member_update(event: ChatMemberUpdated, bot: Bot) -> None:
        if event.chat.type not in {ChatType.SUPERGROUP, ChatType.GROUP}:
            return
        if config.chat_id is not None and event.chat.id != config.chat_id:
            return

        user = event.new_chat_member.user

        # Если пользователь вышел — чистим приветственное сообщение и сбрасываем статус проверки
        if is_member_left(event):
            storage.unmark_verified(event.chat.id, user.id)
            pending = storage.pop(event.chat.id, user.id)
            if pending and pending.welcome_message_id:
                try:
                    await bot.delete_message(
                        chat_id=event.chat.id,
                        message_id=pending.welcome_message_id,
                    )
                except TelegramAPIError:
                    pass
            return

        if not is_new_member_join(event):
            return

        chat_id = event.chat.id
        chat_title = event.chat.title or config.chat_title_fallback
        logger.info(
            "Новый участник user_id=%s (%s) в чате chat_id=%s («%s»)",
            user.id,
            user.full_name,
            chat_id,
            chat_title,
        )

        storage.unmark_verified(chat_id, user.id)
        async with get_user_lock(chat_id, user.id):
            await mute_and_prompt_user(
                bot=bot,
                storage=storage,
                config=config,
                bot_username=bot_username,
                chat_id=chat_id,
                chat_title=chat_title,
                user=user,
            )

    @router.message(CommandStart(), F.chat.type == ChatType.PRIVATE)
    async def on_start(message: Message, command: CommandObject, bot: Bot) -> None:
        user = message.from_user
        if user is None:
            return

        chat_id = parse_start_chat_id(command.args)
        if chat_id is None:
            latest = storage.get_latest_for_user(user.id)
            if latest:
                chat_id = latest.chat_id
            elif config.chat_id is not None:
                chat_id = config.chat_id

        if chat_id is None:
            await message.answer(
                f"Привет, {html.escape(user.first_name or 'друг')}!\n\n"
                f"Я бот проверки входа для чата «{html.escape(config.chat_title_fallback)}». "
                "Вступи в чат и нажми кнопку «ПОДТВЕРДИТЬ 👉», чтобы получить доступ к сообщениям."
            )
            return

        if config.chat_id is not None and chat_id != config.chat_id:
            await message.answer("Этот чат не подключён к боту.")
            return

        # Проверяем подписку сразу при нажатии /start
        try:
            subscribed = await is_user_subscribed(bot, config.channel_id, user.id)
        except TelegramAPIError as exc:
            logger.error(
                "Ошибка проверки подписки на канал %s: %s. "
                "Убедитесь, что бот добавлен администратором в канал!",
                config.channel_id,
                exc,
            )
            await message.answer(
                "Не удалось проверить подписку на канал. Сообщите администратору чата."
            )
            return

        if subscribed:
            try:
                chat_title = await complete_verification(bot, storage, config, chat_id, user.id)
            except TelegramAPIError:
                await message.answer(
                    "Подписка найдена, но не удалось снять ограничения в чате. "
                    "Обратитесь к администратору."
                )
                return

            await message.answer(
                build_verified_text(chat_title),
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            return

        chat_title = await resolve_chat_title(bot, storage, config, chat_id, user.id)
        await message.answer(
            build_dm_prompt_text(user, chat_title, config.channel_url),
            reply_markup=build_dm_prompt_keyboard(config.channel_url, chat_id),
            link_preview_options=LinkPreviewOptions(
                is_disabled=False,
                url=config.channel_url,
            ),
        )

    @router.callback_query(F.data.startswith("verify:"))
    async def on_verify_callback(callback: CallbackQuery, bot: Bot) -> None:
        user = callback.from_user
        raw_chat_id = (callback.data or "").split(":", 1)[1]
        if not raw_chat_id.lstrip("-").isdigit():
            await callback.answer("Некорректные данные проверки.", show_alert=True)
            return

        chat_id = int(raw_chat_id)
        if config.chat_id is not None and chat_id != config.chat_id:
            await callback.answer("Этот чат не подключён к боту.", show_alert=True)
            return

        try:
            subscribed = await is_user_subscribed(bot, config.channel_id, user.id)
        except TelegramAPIError as exc:
            logger.error(
                "Ошибка проверки подписки на канал %s: %s. "
                "Убедитесь, что бот добавлен администратором в канал!",
                config.channel_id,
                exc,
            )
            await callback.answer(
                "Ошибка проверки подписки. Убедитесь, что бот — админ канала.",
                show_alert=True,
            )
            return

        if not subscribed:
            await callback.answer(
                "Подписка на канал не найдена. Подпишись на канал и нажми «Проверить подписку» ещё раз.",
                show_alert=True,
            )
            return

        try:
            chat_title = await complete_verification(bot, storage, config, chat_id, user.id)
        except TelegramAPIError:
            await callback.answer(
                "Подписка есть, но не удалось открыть доступ в чат. Напишите администратору.",
                show_alert=True,
            )
            return

        verified_text = build_verified_text(chat_title)
        if callback.message:
            try:
                await callback.message.edit_text(
                    verified_text,
                    reply_markup=None,
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
            except TelegramAPIError:
                await callback.message.answer(
                    verified_text,
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
        await callback.answer("Доступ открыт!")

    @router.message(Command("id"))
    async def on_id_command(message: Message) -> None:
        """Служебная команда: показывает ID текущего чата (удобно для настройки .env)."""
        chat = message.chat
        title = html.escape(chat.title or chat.full_name or "")
        await message.reply(
            f"<b>ID чата:</b> <code>{chat.id}</code>\n"
            f"<b>Название:</b> {title}\n"
            f"<b>Тип:</b> <code>{chat.type}</code>"
        )

    @router.message(F.chat.type == ChatType.PRIVATE, F.forward_origin)
    async def on_forwarded_in_dm(message: Message) -> None:
        """Если переслать боту пост из канала, он подскажет CHANNEL_ID и CHANNEL_URL."""
        origin = message.forward_origin
        if isinstance(origin, MessageOriginChannel):
            ch = origin.chat
            username_line = f"<b>Username:</b> @{ch.username}\n" if ch.username else ""
            url_line = f"<b>Ссылка:</b> https://t.me/{ch.username}\n" if ch.username else ""
            await message.reply(
                f"<b>Канал:</b> {html.escape(ch.title or '')}\n"
                f"<b>CHANNEL_ID:</b> <code>{ch.id}</code>\n"
                f"{username_line}{url_line}"
            )

    @router.message(F.chat.type.in_({ChatType.SUPERGROUP, ChatType.GROUP}))
    async def on_group_message(message: Message, bot: Bot) -> None:
        """Проверяет подписку у старых участников чата при первой попытке написать."""
        if config.chat_id is not None and message.chat.id != config.chat_id:
            return
        if is_service_message(message):
            return
        if message.sender_chat is not None:
            return

        user = message.from_user
        if user is None or user.is_bot or user.id in TELEGRAM_SERVICE_USER_IDS:
            return

        chat_id = message.chat.id
        if storage.is_verified(chat_id, user.id):
            return

        if await is_chat_admin(bot, chat_id, user.id):
            return

        async with get_user_lock(chat_id, user.id):
            if storage.is_verified(chat_id, user.id):
                return

            # Если пользователь уже ожидает проверки (например, отправил альбом из нескольких фото) —
            # просто удаляем лишнее сообщение, не дублируя приветствие
            if storage.get(chat_id, user.id) is not None:
                try:
                    await message.delete()
                except TelegramAPIError:
                    pass
                return

            try:
                subscribed = await is_user_subscribed(bot, config.channel_id, user.id)
            except TelegramAPIError as exc:
                logger.error(
                    "Не удалось проверить подписку user_id=%s при отправке сообщения: %s",
                    user.id,
                    exc,
                )
                return

            if subscribed:
                storage.mark_verified(chat_id, user.id)
                return

            logger.info(
                "Участник без подписки user_id=%s (%s) написал в chat_id=%s — удаляем сообщение и отправляем на проверку",
                user.id,
                user.full_name,
                chat_id,
            )

            try:
                await message.delete()
            except TelegramAPIError as exc:
                logger.warning(
                    "Не удалось удалить сообщение %s от user_id=%s: %s",
                    message.message_id,
                    user.id,
                    exc,
                )

            chat_title = message.chat.title or config.chat_title_fallback
            await mute_and_prompt_user(
                bot=bot,
                storage=storage,
                config=config,
                bot_username=bot_username,
                chat_id=chat_id,
                chat_title=chat_title,
                user=user,
            )

    return router


async def main() -> None:
    try:
        config = load_config()
    except ValueError as exc:
        logger.error("Ошибка конфигурации: %s", exc)
        sys.exit(1)

    session = AiohttpSession(proxy=config.proxy_url) if config.proxy_url else None
    bot = Bot(
        token=config.bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    try:
        me = await bot.get_me()
        bot_username = me.username or ""
        logger.info("Бот запущен: @%s (id=%s)", bot_username, me.id)
        logger.info("Канал проверки: %s (%s)", config.channel_id, config.channel_url)
        if config.chat_id is not None:
            logger.info("Целевой чат: %s", config.chat_id)
        else:
            logger.info("CHAT_ID не задан — бот будет работать в любой группе, где он администратор.")

        # Проверяем доступ бота к каналу и права администратора при старте
        try:
            channel_chat = await bot.get_chat(config.channel_id)
            logger.info("Канал найден: «%s» (id=%s)", channel_chat.title, channel_chat.id)
            try:
                bot_in_channel = await bot.get_chat_member(config.channel_id, me.id)
                logger.info("Статус бота в канале: %s (проверка подписки работает)", bot_in_channel.status)
            except TelegramAPIError:
                logger.warning(
                    "ВНИМАНИЕ: бот @%s ещё НЕ добавлен администратором в канал «%s»! "
                    "Добавьте его админом в канал, иначе проверка подписки не сможет работать.",
                    bot_username,
                    channel_chat.title,
                )
        except TelegramAPIError as exc:
            logger.warning(
                "Не удалось получить инфо о канале %s: %s. "
                "Не забудьте добавить бота @%s администратором в канал!",
                config.channel_id,
                exc,
                bot_username,
            )

        storage = PendingStorage(config.db_path)
        dp = Dispatcher()
        dp.include_router(create_router(config, storage, bot_username))

        await dp.start_polling(
            bot,
            allowed_updates=["message", "callback_query", "chat_member", "my_chat_member"],
        )
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Бот остановлен.")
