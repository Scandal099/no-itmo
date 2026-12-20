# NO ITMO v4 — Платёжка без ИП/СЗ + Смарт-контракт сплита + Автопополнение OpenRouter

## 1. Почему нельзя пополнить OpenRouter напрямую из смарт-контракта (важно знать)

Раньше у OpenRouter был API-эндпоинт `POST /api/v1/credits/coinbase`, который выдавал calldata для смарт-контракта Coinbase Commerce (`transferTokenPreApproved`). **В 2026 году OpenRouter официально отключил этот эндпоинт (`410 Gone`)** после закрытия старого Coinbase Commerce API.

Сейчас рабочая, 100% автоматическая схема устроена так:
1. **Приём рублей (СБП / карты РФ) без ИП и самозанятости → вывод в USDT/USDC:**
   - **Вариант 1 — Platega (`platega.io`)**: СБП QR от **4%**, карты РФ от **5%**, вывод в **USDT**, подключение физлиц/ботов без ИП.
   - **Вариант 2 — CrystalPay (`crystalpay.io`)**: СБП и карты без ИП + **программный автовывод USDT через API** прямо на два кошелька.
   - **Вариант 3 — `@CryptoBot` (уже работает)**: приём USDT/TON/USDC с 0 модерацией и 0% внутренним сплитом.
2. **Авто-сплит выручки (20% на API-резерв / 80% тебе; для «Свой API» — 2% / 98%):**
   - Работает на **двух уровнях** (можно выбрать любой или оба):
     - **Уровень А — Программный автовывод из CrystalPay / CryptoBot** (`treasury.py`): сервер сам копит до порога (`TREASURY_MIN_PAYOUT_USD=10`) и отправляет 20% на `API_RESERVE_WALLET`, 80% на `OWNER_WALLET`.
     - **Уровень Б — On-chain смарт-контракт `NoItmoSplitter.sol` в сети Base** (газ ~\$0.001 за сплит): ставишь адрес контракта как кошелёк вывода в Platega/CrystalPay → при поступлении USDC сервер (или любой вызов `distribute()`) атомарно на уровне блокчейна режет сумму **20% → `apiReserveWallet` / 80% → `ownerWallet`**.
3. **100% автоматическое пополнение OpenRouter без участия рук:**
   - Привяжи к OpenRouter (**Settings → Credits → Auto Top-Up**, например: *«когда баланс < \$5, пополнить на \$15»*) любую зарубежную криптокарту (**Bybit Card / Bitget Card / RedotPay**).
   - Укажи депозитный USDT/USDC-адрес этой криптокарты как **`API_RESERVE_WALLET`**.
   - **Итог:** человек оплачивает подписку по СБП → 20% сами улетают на криптокарту → 80% сами улетают на твой личный криптокошелёк → когда на OpenRouter остаётся < \$5, OpenRouter сам списывает \$15 с криптокарты!
   - *(Если криптокарты пока нет — просто укажи свой Base USDC-кошелёк в `API_RESERVE_WALLET`; когда на OpenRouter останется < \$10, бот пришлёт тебе сообщение с кнопкой «💳 Пополнить OpenRouter» в 1 клик через Base USDC).*

---

## 2. Подключение Platega (СБП QR от 4% → USDT)

1. Зарегистрируйся на `platega.io` (подключают боты без ИП/СЗ).
2. В настройках мерчанта укажи Webhook URL:
   `https://no-itmo-scandal099.waw0.amvera.tech/v1/webhooks/platega`
3. Добавь переменные окружения на Amvera:
   ```env
   PLATEGA_MERCHANT_ID=ваш-uuid-мерчанта
   PLATEGA_SECRET_KEY=ваш-секретный-ключ
   PLATEGA_PAYMENT_METHOD=2
   ```
   *(Метод `2` — СБП QR, метод `10` — карты РФ).*
4. Как только переменные заданы — кнопка **«⚡ Оплатить СБП / Картой РФ»** автоматически появляется первой в боте и в Mini App!

---

## 3. Подключение CrystalPay (СБП → программный автовывод USDT на 2 кошелька)

1. Создай кассу на `crystalpay.io` (через ТГ-бота/кабинет, без ИП).
2. В настройках кассы укажи Callback URL:
   `https://no-itmo-scandal099.waw0.amvera.tech/v1/webhooks/crystalpay`
3. Добавь в переменные окружения на Amvera:
   ```env
   CRYSTALPAY_LOGIN=логин_кассы
   CRYSTALPAY_SECRET=секретный_ключ_1
   CRYSTALPAY_SALT=секретный_ключ_2_salt
   CRYSTALPAY_AUTO_PAYOUT=true
   CRYSTALPAY_PAYOUT_METHOD=USDTTRC
   API_RESERVE_WALLET=адрес_кошелька_криптокарты_или_резерва
   OWNER_WALLET=твой_личный_USDT_кошелёк
   TREASURY_API_SHARE_PCT=20
   TREASURY_MIN_PAYOUT_USD=10
   ```

---

## 4. Деплой смарт-контракта `NoItmoSplitter.sol` на Base (2 минуты в Remix)

1. Открой [remix.ethereum.org](https://remix.ethereum.org), вставь код из `NoItmoSplitter.sol`, скомпилируй под Solidity `0.8.24`.
2. В MetaMask / Rabby выбери сеть **Base Mainnet** (`Chain ID: 8453`, нужно ~\$0.20 в ETH на Base на газ).
3. Нажми **Deploy** с 4 аргументами конструктора:
   - `_token`: `0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913` *(официальный USDC на Base)*
   - `_apiReserveWallet`: твой адрес резерва / криптокарты на Base
   - `_ownerWallet`: твой личный адрес прибыли на Base
   - `_apiShareBps`: `2000` *(20% на API, 80% тебе; можно менять в любой момент через `setApiShareBps`)*
4. Скопируй адрес задеплоенного контракта и пропиши на сервере:
   ```env
   SPLITTER_CONTRACT_ADDRESS=0xАдресТвоегоКонтракта
   SPLITTER_RPC_URL=https://mainnet.base.org
   SPLITTER_CALLER_PRIVATE_KEY=0xПриватныйКлючОтдельногоГазКошелька_С_1$_ETH
   ```
   *(Ключ для вызова `distribute()` не имеет прав владельца и НЕ может вывести деньги куда-либо ещё — контракт жёстко шлёт 20%/80% только на твои адреса).*

---

## 5. Команды управления в боте (только для `ADMIN_TG_ID`)

- `/treasury` — сводка: выручка, сколько ушло в API-резерв, сколько чистой прибыли, живой баланс OpenRouter и баланс USDC на смарт-контракте.
- `/split_now` — принудительно запустить сплит / вызов смарт-контракта прямо сейчас.
