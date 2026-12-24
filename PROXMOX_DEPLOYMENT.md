# 🚀 Розгортання на Proxmox

Детальна інструкція з розгортання NKON Monitor на Proxmox сервері.

## 📊 Рекомендований варіант: LXC контейнер

> [!IMPORTANT]
> **Рекомендуємо LXC контейнер** замість встановлення безпосередньо на Proxmox хост через кращу ізоляцію, безпеку та простоту управління.

### Чому LXC?
- ✅ Ізоляція від хост-системи
- ✅ Легке бекапування (один клік)
- ✅ Мінімальне споживання ресурсів
- ✅ Легко видалити без залишків
- ✅ Не захаращує Proxmox хост пакетами

---

## 🐧 Варіант 1: Розгортання в LXC контейнері (Рекомендовано)

### Крок 1: Створення LXC контейнера

> [!TIP]
> **Два способи створення:** Оберіть зручний для вас варіант - графічний інтерфейс (простіше) або командний рядок (швидше для досвідчених користувачів).

---

#### Варіант A: Через Web UI (Рекомендовано для новачків)

1. **Відкрийте Proxmox Web UI**
2. **Натисніть "Create CT"** (Create Container)
3. **Налаштування контейнера:**

   **General:**
   - Node: оберіть ваш Proxmox node
   - CT ID: автоматично (наприклад, 100) або вкажіть вручну
   - Hostname: `nkon-monitor`
   - Password: встановіть root пароль
   - ☑ Unprivileged container (рекомендовано)

   **Template:**
   - Storage: `local`
   - Template: `ubuntu-22.04-standard` або `debian-12-standard`
   
   > [!NOTE]
   > Якщо template не завантажений, спочатку завантажте його:
   > Storage → CT Templates → Templates → Download

   **Resources:**
   - Memory (RAM): `512 MB` (достатньо)
   - Swap: `512 MB`
   - CPU cores: `1`

   **Root Disk:**
   - Storage: `local-lvm` (або інший доступний)
   - Disk size: `4 GB` (більше ніж достатньо)

   **Network:**
   - Bridge: `vmbr0`
   
   > [!TIP]
   > **Рекомендуємо статичний IP** для стабільності підключення
   
   **Варіант 1: Статичний IP (рекомендовано для серверів)**
   - IPv4: Static
   - IP: `192.168.1.100/24` (замініть на вашу мережу)
   - Gateway: `192.168.1.1` (замініть на ваш шлюз)
   
   **Варіант 2: DHCP (простіше для тестування)**
   - IPv4: DHCP ☑
   
   **IPv6:** DHCP (опціонально)

   **DNS:**
   - Use host settings ☑
   - Або вкажіть вручну: `8.8.8.8`, `8.8.4.4`

4. **Натисніть "Finish"**
5. **Start** контейнер (правий клік → Start)
6. **Налаштуйте автозапуск:** Options → Start at boot ☑

---

#### Варіант B: Через CLI (Швидке автоматичне створення)

> [!IMPORTANT]
> **Передумови:** Template повинен бути завантажений. Перевірте: `pveam available` або завантажте: `pveam download local ubuntu-22.04-standard_22.04-1_amd64.tar.zst`

**Скрипт для автоматичного створення:**

```bash
#!/bin/bash
# Скрипт створення LXC контейнера для NKON Monitor
# Виконувати на Proxmox хості (не в LXC!)

# Змінні конфігурації для контейнера
CTID=100                    # ID контейнера (змініть якщо вже зайнято)
HOSTNAME="nkon-monitor"     # вкажіть hostname
PASSWORD="YourSecurePassword123"  # ЗМІНІТЬ на власний пароль!
TEMPLATE="local:vztmpl/ubuntu-22.04-standard_22.04-1_amd64.tar.zst"
STORAGE="local-lvm"         # вкажіть сховище розміщення контейнера
RAM=512                     # MB
SWAP=512                    # MB
DISK=4                      # GB
CORES=1                     # кількість ядер
BRIDGE="vmbr0"              # вкажіть мережевий міст 

# Мережа - оберіть один з варіантів:
# Варіант 1: DHCP (для тестування)
NET_CONFIG="ip=dhcp"

# Варіант 2: Статичний IP (рекомендовано для production)
# Розкоментуйте та налаштуйте:
# NET_CONFIG="ip=192.168.1.100/24,gw=192.168.1.1"

# Створення контейнера
pct create $CTID $TEMPLATE \
  --hostname $HOSTNAME \
  --password $PASSWORD \
  --memory $RAM \
  --swap $SWAP \
  --cores $CORES \
  --rootfs $STORAGE:$DISK \
  --net0 name=eth0,bridge=$BRIDGE,$NET_CONFIG \
  --nameserver 8.8.8.8 \
  --nameserver 8.8.4.4 \
  --unprivileged 1 \
  --onboot 1 \
  --features nesting=1 \
  --start 1

echo "✅ LXC контейнер створено і запущено!"
echo "📋 ID: $CTID"
echo "🔐 Password: $PASSWORD"
echo "🌐 Hostname: $HOSTNAME"
echo ""
echo "Підключитися: pct enter $CTID"
```

**Використання скрипта:**

1. **Завантажте скрипт на Proxmox хост:** (Рекомендовано - швидко!)
   ```bash
   # Завантаження напряму з GitHub
   wget https://raw.githubusercontent.com/borya-mbi/nkon-informer/main/create_lxc.sh
   
   # Зробіть його виконуваним
   chmod +x create_lxc.sh
   
   # Відкрийте для редагування
   nano create_lxc.sh
   ```

2. **Або створіть вручну (copy-paste):**
   ```bash
   nano create_lxc.sh
   # Вставте код скрипта
   # Ctrl+O, Enter, Ctrl+X
   ```

2. **Налаштуйте параметри:**
   ```bash
   # Відредагуйте змінні у скрипті:
   # - CTID (якщо 100 вже зайнято)
   # - PASSWORD (обов'язково змініть!)
   # - TEMPLATE (якщо використовуєте інший)
   ```

3. **Зробіть скрипт виконуваним (якщо ще не зробили):**
   ```bash
   chmod +x create_lxc.sh
   ```

4. **Запустіть:**
   ```bash
   ./create_lxc.sh
   ```

**Перевірка створення:**
```bash
# Список контейнерів
pct list

# Статус
pct status 100

# Підключення
pct enter 100
```

---

#### Ручне створення через CLI (для досвідчених)

Якщо хочете більше контролю:

```bash
# 1. Перевірте доступні templates
pveam available | grep ubuntu

# 2. Завантажте template (якщо потрібно)
pveam download local ubuntu-22.04-standard_22.04-1_amd64.tar.zst

# 3. Знайдіть вільний CTID
pvesh get /cluster/resources --type vm | grep -o 'vmid":[0-9]*'

# 4. Створіть контейнер
pct create 100 local:vztmpl/ubuntu-22.04-standard_22.04-1_amd64.tar.zst \
  --hostname nkon-monitor \
  --password YourPassword \
  --memory 512 \
  --swap 512 \
  --cores 1 \
  --rootfs local-lvm:4 \
  --net0 name=eth0,bridge=vmbr0,ip=dhcp \
  --unprivileged 1

# 5. Налаштуйте автозапуск
pct set 100 -onboot 1

# 6. Запустіть контейнер
pct start 100

# 7. Підключіться
pct enter 100
```


### Крок 2: Підключення до контейнера

```bash
# З Proxmox Shell або SSH
pct enter <CTID>  # наприклад: pct enter 100

# Або через Web UI: Console → Shell
```

### Крок 3: Встановлення залежностей

```bash
# Оновлення системи
apt update && apt upgrade -y

# Встановлення Python та інструментів
apt install -y python3 python3-pip python3-venv git

# Встановлення Chrome для Selenium (headless)
wget https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
apt install -y ./google-chrome-stable_current_amd64.deb
rm google-chrome-stable_current_amd64.deb

# Перевірка
python3 --version
google-chrome --version
```

### Крок 4: Завантаження проєкту

**Варіант А: Якщо у вас є Git репозиторій**
```bash
cd /root
git clone https://github.com/borya-mbi/nkon-informer.git nkon-informer
cd nkon-informer
```

**Варіант Б: Ручне копіювання через SCP**
```bash
# На вашому Windows комп'ютері (в PowerShell):
# scp -r H:\Work\MBI\Education\AG\nkon-informer root@<PROXMOX_IP>:/root/

# Потім в LXC:
cd /root/nkon-informer
```

**Варіант В: Створення вручну в LXC**
```bash
mkdir -p /root/nkon-informer
cd /root/nkon-informer

# Завантажте файли через Web UI Console (copy-paste) або використайте nano/vim
```

### Крок 5: Налаштування Python середовища

```bash
cd /root/nkon-informer

# Створення віртуального середовища
python3 -m venv venv

# Активація
source venv/bin/activate

# Встановлення залежностей
pip install -r requirements.txt
```

### Крок 6: Налаштування проекту

**Варіант А: Автоматичне налаштування (Рекомендовано)**
```bash
# Зробіть скрипт виконуваним
chmod +x setup_env.sh

# Запустіть інтерактивне налаштування
./setup_env.sh
```
Скрипт запитає всі необхідні дані, **запропонує налаштувати час (Kyiv)** та автоматично створить безпечний файл `.env`.

**Варіант Б: Ручне налаштування**
Якщо ви налаштовуєте вручну, не забудьте перевірити час:
```bash
# Встановити Київський час
timedatectl set-timezone Europe/Kyiv
date
```

**Створення конфігурації (.env) вручну:**
```bash
# Скопіюйте приклад
cp .env.example .env

# Відредагуйте файл
nano .env
```
Вставте ваші дані та збережіть (`Ctrl+O`, `Enter`, `Ctrl+X`).

### Крок 7: Тестування

```bash
# Активуйте venv якщо ще не активоване
source venv/bin/activate

# Тестовий запуск БЕЗ Telegram
python nkon_monitor.py --dry-run

# Реальний запуск З Telegram
python nkon_monitor.py
```

Якщо все працює - ви отримаєте Telegram повідомлення! ✅

### Крок 8: Налаштування автозапуску через cron

```bash
# Відкрийте crontab
crontab -e

# Виберіть редактор (зазвичай nano: опція 1)
```

Додайте наступний рядок (запуск щодня о 9:00):

```cron
0 9 * * * cd /root/nkon-informer && /root/nkon-informer/venv/bin/python /root/nkon-informer/nkon_monitor.py --no-stdout-log >> /root/nkon-informer/nkon_cron.log 2>&1
```

> [!TIP]
> **Оптимізація записів на диск (ZFS / SSD):** Прапорець `--no-stdout-log` (або `LOG_TO_STDOUT=false` у `.env`) вимикає дублювання звичайних INFO-логів у `nkon_cron.log` — вони пишуться лише в `nkon_monitor.log` (із вбудованою ротацією), а `nkon_cron.log` лишається порожнім до першої неперехопленої помилки/traceback. Ефемерні файли (`last_proxy.txt`, `empty_runs.txt`, `last_alert.txt`) на Linux автоматично зберігаються в RAM (`/dev/shm/nkon-informer`).

**Інші розклади:**
```cron
# Кожні 15 хвилин (96 запусків/день — оптимально із --no-stdout-log та /dev/shm)
*/15 * * * * cd /root/nkon-informer && /root/nkon-informer/venv/bin/python /root/nkon-informer/nkon_monitor.py --no-stdout-log >> /root/nkon-informer/nkon_cron.log 2>&1

# Кожні 6 годин
0 */6 * * * cd /root/nkon-informer && /root/nkon-informer/venv/bin/python /root/nkon-informer/nkon_monitor.py --no-stdout-log >> /root/nkon-informer/nkon_cron.log 2>&1

# Тричі на день (9:00, 15:00, 21:00)
0 9,15,21 * * * cd /root/nkon-informer && /root/nkon-informer/venv/bin/python /root/nkon-informer/nkon_monitor.py --no-stdout-log >> /root/nkon-informer/nkon_cron.log 2>&1

# Кожну годину
0 * * * * cd /root/nkon-informer && /root/nkon-informer/venv/bin/python /root/nkon-informer/nkon_monitor.py --no-stdout-log >> /root/nkon-informer/nkon_cron.log 2>&1
```

Збережіть: `Ctrl+O`, `Enter`, `Ctrl+X`

**Перевірка cron:**
```bash
# Список активних завдань
crontab -l

# Перегляд основного логу
tail -f /root/nkon-informer/nkon_monitor.log

# Перегляд аварійного cron логу (порожній при штатній роботі з --no-stdout-log)
tail -f /root/nkon-informer/nkon_cron.log
```

### Крок 9: Налаштування керування логами (Logrotate)

Файл `nkon_cron.log` може швидко зростати. Щоб налаштувати його автоматичну ротацію:

```bash
cd /root/nkon-informer
chmod +x setup_logs.sh
./setup_logs.sh
```

Це створить конфігурацію в `/etc/logrotate.d/nkon-monitor`, яка буде щодня перевіряти лог і зберігати архіви за останні 7 днів.

### Крок 10: Налаштування автозапуску LXC (опціонально)

Щоб контейнер автоматично запускався після перезавантаження Proxmox:

```bash
# На Proxmox хості (не в LXC!)
pct set <CTID> -onboot 1  # наприклад: pct set 100 -onboot 1
```

---

## 🖥️ Варіант 2: Безпосередньо на Proxmox хості (НЕ рекомендовано)

> [!WARNING]
> Цей варіант використовуйте тільки якщо у вас немає можливості створити LXC або у вас особливі вимоги.

Кроки аналогічні до LXC варіанту, але виконуються в Proxmox Shell:

1. SSH до Proxmox хоста
2. Встановіть залежності (як у Кроці 3)
3. Створіть директорію `/opt/nkon-informer`
4. Скопіюйте файли проєкту
5. Налаштуйте venv та cron

```bash
# Приклад
cd /opt
mkdir nkon-informer
cd nkon-informer
# ... решта кроків як у LXC
```

---

## 🔧 Управління контейнером

### Основні команди Proxmox:

```bash
# Запуск контейнера
pct start <CTID>

# Зупинка контейнера
pct stop <CTID>

# Перезапуск контейнера
pct restart <CTID>

# Підключення до консолі
pct enter <CTID>

# Перегляд статусу
pct status <CTID>

# Видалення контейнера
pct destroy <CTID>
```

### Бекапування:

**Через Web UI:**
```
Datacenter → Backup → Create Backup
- Select VM/CT: ваш NKON container
- Mode: Snapshot або Stop
- Compression: ZSTD (швидко + ефективно)
```

**Через CLI:**
```bash
vzdump <CTID> --mode snapshot --compress zstd
```

### Оновлення скрипта:

> [!IMPORTANT]
> **Спосіб оновлення залежить від того, як ви встановлювали проєкт спочатку!**

#### Варіант A: Якщо встановлювали через Git Clone

```bash
# Підключіться до контейнера
pct enter <CTID>
cd /root/nkon-informer
source venv/bin/activate

# Отримайте оновлення з репозиторію
git pull

# Оновіть Python залежності
pip install -r requirements.txt

# Перевірка
python nkon_monitor.py --dry-run
```

#### Варіант B: Якщо встановлювали через SCP

```bash
# 1. На вашому Windows комп'ютері (PowerShell):
# Скопіюйте оновлені файли на сервер
scp -r H:\Work\MBI\Education\AG\nkon-informer\*.py root@<LXC_IP>:/root/nkon-informer/
scp H:\Work\MBI\Education\AG\nkon-informer\requirements.txt root@<LXC_IP>:/root/nkon-informer/

# 2. В LXC контейнері:
pct enter <CTID>
cd /root/nkon-informer
source venv/bin/activate

# Оновіть залежності
pip install -r requirements.txt

# Перевірка
python nkon_monitor.py --dry-run
```

#### Варіант C: Ручне оновлення файлів

```bash
# 1. Відкрийте Proxmox Web UI → Console вашого LXC
# 2. Відредагуйте файли через nano/vim:
nano /root/nkon-informer/nkon_monitor.py

# Або скопіюйте вміст через copy-paste в консолі

# 3. Активуйте venv
cd /root/nkon-informer
source venv/bin/activate

# 4. Оновіть залежності
pip install -r requirements.txt

# 5. Перевірка
python nkon_monitor.py --dry-run
```

**Після успішного тестування скрипт автоматично запуститься за розкладом cron.**

---

## 📊 Моніторинг та логи

### Перегляд логів:

```bash
# В LXC контейнері
cd /root/nkon-informer

# Основний лог скрипта
tail -f nkon_monitor.log

# Cron лог
tail -f nkon_cron.log
```

### Перевірка роботи cron:

```bash
# Перегляд системного логу cron
grep CRON /var/log/syslog | tail -20

# Ручний запуск для тестування
cd /root/nkon-informer
source venv/bin/activate
python nkon_monitor.py
```

---

## 🛡️ Безпека

1. **Обмежте права доступу до .env:**
   ```bash
   chmod 600 .env
   ```

2. **Не публікуйте .env в Git:**
   ```bash
   # Перевірте .gitignore
   cat .gitignore | grep .env
   ```

3. **Регулярно оновлюйте систему:**
   ```bash
   apt update && apt upgrade -y
   ```

4. **Налаштуйте firewall (опціонально):**
   ```bash
   # LXC потребує доступу тільки до інтернету (вихідний трафік)
   # Вхідний трафік не потрібен
   ```

---

## ❓ Troubleshooting

### Chrome не запускається в контейнері

```bash
# Встановіть додаткові залежності
apt install -y fonts-liberation libasound2 libatk-bridge2.0-0 libatk1.0-0 \
  libatspi2.0-0 libcups2 libdbus-1-3 libdrm2 libgbm1 libgtk-3-0 libnspr4 \
  libnss3 libwayland-client0 libxcomposite1 libxdamage1 libxfixes3 \
  libxkbcommon0 libxrandr2 xdg-utils
```

### Cron не виконується

```bash
# Перевірте статус cron
systemctl status cron

# Перезапустіть cron
systemctl restart cron

# Перевірте синтаксис crontab
crontab -l
```

### Немає інтернету в LXC

```bash
# Перевірте мережу
ping google.com

# Перевірте DNS
cat /etc/resolv.conf

# Якщо DNS не працює, додайте Google DNS
echo "nameserver 8.8.8.8" >> /etc/resolv.conf
```

---

## 📈 Рекомендовані ресурси для LXC

| Параметр | Мінімум | Рекомендовано |
|----------|---------|---------------|
| RAM      | 256 MB  | 512 MB        |
| CPU      | 1 core  | 1 core        |
| Disk     | 2 GB    | 4 GB          |
| Network  | 100 Mbps| 1 Gbps        |

---

**Готово! Ваш NKON Monitor працює в ізольованому LXC контейнері! 🎉**
