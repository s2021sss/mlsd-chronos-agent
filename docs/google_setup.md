# Подключение Telegram и Google Calendar

Инструкция для запуска сервиса на своих аккаунтах: бот в Telegram, проект в Google Cloud с OAuth-клиентом и первый вход. Всё делается один раз и занимает около 20 минут. Короткая версия запуска есть в [README](../README.md#запуск-сервиса), архитектура в разделе 4 [дизайн-документа](ml_system_design_doc.md#4-внедрение).

Сервис хранит три секрета: токен бота, JSON OAuth-клиента Google и ключи, которые генерируются локально. Все они лежат в корне репозитория в `.env` и `client_secret.json`. Оба файла игнорируются git и Docker, а в чат, issue или PR их пересылать нельзя.

## 1. Бот в Telegram

1. Откройте [@BotFather](https://t.me/BotFather) и отправьте `/newbot`.
2. Задайте отображаемое имя, например `Chronos Bot`, и имя пользователя, которое заканчивается на `bot`.
3. BotFather пришлёт токен вида `123456789:AA...`. Добавьте его в `.env`:

```bash
echo "TELEGRAM_BOT_TOKEN=123456789:AA..." >> .env
```

Если этот бот раньше работал через webhook, ничего делать не нужно: при старте сервис сам снимает webhook, иначе Telegram не отдаёт сообщения через long polling.

## 2. Проект в Google Cloud

1. Откройте [console.cloud.google.com](https://console.cloud.google.com/) и создайте проект, например `chronos`. Если консоль просит включить двухэтапную проверку, включите её на [странице аккаунта](https://myaccount.google.com/signinoptions/two-step-verification), без неё консоль не откроется.
2. Включите два API: на каждой странице выберите свой проект и нажмите **Enable**.
   - [Google Calendar API](https://console.cloud.google.com/apis/library/calendar-json.googleapis.com)
   - [Google Tasks API](https://console.cloud.google.com/apis/library/tasks.googleapis.com)

## 3. Экран согласия OAuth

Экран согласия это страница, на которой Google спрашивает пользователя, можно ли сервису работать с его календарём. Настраивается он в разделе [Google Auth Platform](https://console.cloud.google.com/auth/overview).

1. Нажмите **Get started**. Укажите App name `Chronos Agent` и в User support email свой Gmail.
2. В **Audience** выберите **External**. Вариант Internal не подойдёт даже при наличии организации: он работает только для аккаунтов Google Workspace этой организации.
3. В контактном email укажите свой Gmail, примите условия и нажмите **Create**.
4. В разделе **Audience** проверьте, что Publishing status стоит **Testing**, и в **Test users** добавьте свой Gmail. Позже сюда же добавляются Gmail участников пилота, всего до 100 адресов. Войти может только тот, кто есть в этом списке.
5. В разделе **Data access** нажмите **Add or remove scopes** и отметьте три области. Если какой-то нет в списке, вставьте её адрес в поле **Manually add scopes**. Затем нажмите **Save**.
   - `https://www.googleapis.com/auth/calendar.events`: создание, перенос и удаление событий
   - `https://www.googleapis.com/auth/calendar.readonly`: чтение календаря для снимка и поиска свободного времени
   - `https://www.googleapis.com/auth/tasks`: задачи Google Tasks

В статусе Testing приложение не проходит проверку Google, поэтому у него два ограничения. Refresh-токен живёт 7 дней, после этого бот сам пришлёт ссылку для повторного входа. А при входе Google показывает предупреждение «Google hasn't verified this app», его нужно пропустить (шаг 6).

## 4. OAuth-клиент

1. В разделе [Clients](https://console.cloud.google.com/auth/clients) нажмите **Create client**.
2. Application type **Web application**, имя например `chronos-local`.
3. В **Authorized redirect URIs** добавьте `http://localhost:8000/oauth/callback`. Адрес должен совпадать с этим символ в символ, без слеша на конце.
4. Нажмите **Create** и сразу скачайте JSON (**Download JSON**). Google показывает секрет клиента только при создании. Если вы его не сохранили, создайте новый секрет на странице клиента.
5. Переложите файл в корень репозитория:

```bash
mv ~/Downloads/client_secret_*.json client_secret.json
```

Сервис проверяет при старте, что в файле клиент типа Web application и что в нём есть нужный redirect URI. Если что-то не так, API не запустится и напишет причину в лог.

## 5. Ключи сервиса

Два ключа генерируются локально и нужны только этому сервису.

- `CHRONOS_API_TOKEN` это общий пароль бота и API: бот передаёт его в каждом запросе, а API отклоняет запросы без него.
- `CHRONOS_TOKEN_KEY` это ключ, которым шифруются токены Google в базе. Если его поменять, сохранённые токены перестанут расшифровываться, и всем придётся войти в Google заново. Поэтому генерируйте его один раз и не перезаписывайте.

```bash
cat >> .env <<EOF
CHRONOS_API_TOKEN=$(openssl rand -hex 32)
CHRONOS_TOKEN_KEY=$(uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
EOF
chmod 600 .env client_secret.json
git check-ignore .env client_secret.json   # должны напечататься оба имени
```

В том же `.env` должны быть ключи модели `LLM_BASE_URL` и `LLM_API_KEY`, пример всех переменных лежит в [.env.example](../.env.example). Перед запуском стоит проверить, что каждая переменная записана один раз. Команда выводит только имена, значения не показываются:

```bash
grep -v '^#' .env | cut -d= -f1 | sort | uniq -c
```

## 6. Запуск и первый вход

1. Запустите Docker Desktop и сервис:

```bash
docker compose up --build
```

2. Дождитесь, пока у API появится статус `healthy`, а в логе бота строка `Run polling for bot`. Проверить можно в соседнем терминале: `docker compose ps`.
3. Напишите боту `/start` и нажмите **Подключить Google Calendar**. Ссылку нужно открыть на том же компьютере, где запущен сервис, потому что Google вернёт браузер на `localhost`.
4. Выберите аккаунт из списка тестовых пользователей. На предупреждении «Google hasn't verified this app» нажмите **Continue** и разрешите все три доступа.
5. Браузер покажет «Готово, Google Calendar подключён», а бот пришлёт такое же сообщение в Telegram.
6. Отправьте боту, например, «завтра в 15 созвон с Петей», нажмите **Подтвердить** и проверьте событие в [Google Calendar](https://calendar.google.com/).

Токены хранятся в томе `chronos-data`, поэтому после перезапуска контейнеров входить заново не нужно.

## Повторный вход и отключение

Чтобы отключить сервис от аккаунта, откройте [myaccount.google.com/connections](https://myaccount.google.com/connections), найдите `Chronos Agent` и удалите доступ. На следующее сообщение бот ответит ссылкой для входа и удалит у себя старые токены. Так же можно проверить вход с нуля.

`docker compose down -v` удаляет том `chronos-data` вместе с базой: пользователей, планы, напоминания и токены. Это необратимо, и для повторного входа так делать не нужно.

## Пилот на сервере

На сервере redirect на `localhost` не подойдёт. Нужен домен с HTTPS перед API (например, Caddy с сертификатом Let's Encrypt), второй redirect URI вида `https://<домен>/oauth/callback` в настройках клиента и переменная `GOOGLE_REDIRECT_URI` с этим адресом в `.env`. Подробнее в разделе 4.2 дизайн-документа.
