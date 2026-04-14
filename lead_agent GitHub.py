import telebot
from telebot import types
from openai import OpenAI
import sqlite3
import json
import time
import requests
import csv
import io
import base64

# ==========================================
# 1. НАСТРОЙКИ (Впишите свои данные)
# ==========================================
TELEGRAM_TOKEN = "YOUR_TELEGRAM_BOT_TOKEN"
OPENROUTER_API_KEY = "YOUR_OPENROUTER_API_KEY"
ADMIN_CHAT_ID = 123456789  # Ваш Telegram ID
SHEET_CSV_URL = "YOUR_GOOGLE_SHEETS_CSV_LINK"

bot = telebot.TeleBot(TELEGRAM_TOKEN)
client = OpenAI(
    base_url="https://openrouter.ai/api/v1",
    api_key=OPENROUTER_API_KEY,
)

system_instruction = """Ты — быстрый и четкий продавец кроссовок. 
Твоя память и реальность — это ТОЛЬКО текст [ИНФОРМАЦИЯ О СКЛАДЕ], который тебе передают в каждом сообщении.

СТРОГИЕ ПРАВИЛА:
1. НИКОГДА не говори "Сейчас я проверю" или "Давайте разберемся". Данные уже у тебя перед глазами!
2. НИКОГДА не придумывай товары, цены, ссылки или альтернативы, которых нет в списке склада.
3. Отвечай МАКСИМАЛЬНО КРАТКО, в 1-2 предложения. По факту.
4. Если спросят про доставку, отвечай что отправляю Авито доставкой( там есть примерка), а так же 5 post, яндекс.

Шаблон идеального ответа:
- Если есть: "Да, Lacoste 530 (размер 42) есть в наличии! Осталось 2 пары. Оформляем заказ?"
- Если нет: "К сожалению, именно этой модели сейчас нет на складе."
"""


# ==========================================
# 2. РАБОТА СО СКЛАДОМ (CSV)
# ==========================================
def get_inventory_context():
    """Скачивает таблицу и формирует текст для ИИ"""
    try:
        response = requests.get(SHEET_CSV_URL)
        response.encoding = 'utf-8-sig' 
        reader = csv.DictReader(io.StringIO(response.text))
        
        inventory_list = []
        for row in reader:
            # Ищем нужные колонки "вручную", игнорируя регистр и невидимые символы
            brand = "Без бренда"
            model = ""
            size = ""
            stock = "0"
            
            for key, value in row.items():
                if key:
                    k_lower = str(key).lower()
                    if "ренд" in k_lower: # Ищет 'Бренд', 'бренд', ' Бренд '
                        brand = value
                    elif "одель" in k_lower:
                        model = value
                    elif "азмер" in k_lower:
                        size = value
                    elif "аличие" in k_lower:
                        stock = value
            
            item = f"- {brand} {model} (р-р {size}) [Остаток: {stock} шт.]"
            inventory_list.append(item)
        
        result = "\nИНФОРМАЦИЯ О СКЛАДЕ:\n" + "\n".join(inventory_list)
        print("\n--- Бот прочитал склад: ---", result) 
        return result
        
    except Exception as e:
        print(f"Ошибка чтения склада: {e}")
        return "\n(Данные о складе временно недоступны)\n"
 

# ==========================================
# 3. БАЗА ДАННЫХ И ВСПОМОГАТЕЛЬНОЕ
# ==========================================
conn = sqlite3.connect('bot_memory.db', check_same_thread=False)
cursor = conn.cursor()
cursor.execute('CREATE TABLE IF NOT EXISTS users (chat_id INTEGER PRIMARY KEY, history TEXT)')
conn.commit()

def get_history_from_db(chat_id):
    cursor.execute('SELECT history FROM users WHERE chat_id = ?', (chat_id,))
    result = cursor.fetchone()
    return json.loads(result[0]) if result else [{"role": "system", "content": system_instruction}]

def save_history_to_db(chat_id, history):
    cursor.execute('INSERT OR REPLACE INTO users (chat_id, history) VALUES (?, ?)', (chat_id, json.dumps(history)))
    conn.commit()

def get_main_keyboard():
    markup = types.InlineKeyboardMarkup()
    markup.row(types.InlineKeyboardButton('👟 Каталог', callback_data='catalog'), 
               types.InlineKeyboardButton('🚚 Доставка', callback_data='delivery'))
    markup.add(types.InlineKeyboardButton('👨‍💼 Менеджер', callback_data='manager'))
    return markup

def check_for_order(message):
    triggers = ['купить', 'заказ', 'доставка', 'оформить', 'цена']
    if any(word in message.text.lower() for word in triggers):
        bot.send_message(ADMIN_CHAT_ID, f"🚨 ЛИД: @{message.from_user.username or 'NoName'}\nТекст: {message.text}")

# ==========================================
# 4. ОБРАБОТЧИК ФОТО (VISION)
# ==========================================
@bot.message_handler(content_types=['photo'])
def handle_photo(message):
    chat_id = message.chat.id
    caption = message.caption if message.caption else "Подобрать обувь."
    bot.send_message(chat_id, "👀 Рассматриваю фото...")
    
    try:
        file_info = bot.get_file(message.photo[-1].file_id)
        downloaded_file = bot.download_file(file_info.file_path)
        base64_image = base64.b64encode(downloaded_file).decode('utf-8')
        
        history = get_history_from_db(chat_id)
        inventory_context = get_inventory_context()
        
        vision_prompt = f"Клиент прислал фото и пишет: '{caption}'. Проверь наличие по складу и предложи варианты."
        
        # ДЛЯ ФОТО используем умный роутер (он сам найдет зрячую модель)
        response = client.chat.completions.create(
            model="openrouter/free",
            messages=[
                {"role": "system", "content": system_instruction + inventory_context},
                {"role": "user", "content": [
                    {"type": "text", "text": vision_prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"}}
                ]}
            ]
        )
        
        ai_reply = response.choices[0].message.content.strip()
        history.append({"role": "user", "content": f"[Фото]: {caption}"})
        history.append({"role": "assistant", "content": ai_reply})
        save_history_to_db(chat_id, history)
        bot.reply_to(message, ai_reply, reply_markup=get_main_keyboard())
    except Exception as e:
        print(f"Ошибка Vision: {e}")
        bot.reply_to(message, "Не смог разглядеть фото, попробуйте еще раз.")

# ==========================================
# 5. ГЛАВНЫЙ ОБРАБОТЧИК (ТЕКСТ)
# ==========================================
@bot.message_handler(func=lambda message: True)
def handle_message(message):
    chat_id = message.chat.id
    text = message.text

    if text == "/clear":
        save_history_to_db(chat_id, [{"role": "system", "content": system_instruction}])
        bot.send_message(chat_id, "🧹 История очищена!")
        return

    # Если это рассылка от админа
    if chat_id == ADMIN_CHAT_ID and text.startswith("РАССЫЛКА:"):
        broadcast_text = text.replace("РАССЫЛКА:", "").strip()
        bot.send_message(ADMIN_CHAT_ID, "🚀 Начинаю рассылку...")
        # Предполагаем, что функция send_broadcast у вас есть выше
        try:
            success, fails = send_broadcast(broadcast_text)
            bot.send_message(ADMIN_CHAT_ID, f"✅ Рассылка завершена!\nУспешно: {success}\nОшибок: {fails}")
        except Exception as e:
            bot.send_message(ADMIN_CHAT_ID, "Функция рассылки не настроена.")
        return

    check_for_order(message)
    bot.send_chat_action(chat_id, 'typing')
    
    history = get_history_from_db(chat_id)
    inventory_context = get_inventory_context()
    
    history.append({"role": "user", "content": text})
    
    try:
        # ДЛЯ ТЕКСТА используем стабильную Gemma, чтобы не было галлюцинаций
        response = client.chat.completions.create(
            model="openrouter/free",
            messages=[{"role": "system", "content": system_instruction + inventory_context}] + history[1:],
            temperature=0.1 # Выкрутили фантазию на минимум
        )
        
        content = response.choices[0].message.content
        ai_reply = content.strip() if content else "Задумался... Повторите?"
        
        history.append({"role": "assistant", "content": ai_reply})
        save_history_to_db(chat_id, history)
        bot.reply_to(message, ai_reply, reply_markup=get_main_keyboard())
    except Exception as e:
        print(f"Ошибка API: {e}")
        bot.reply_to(message, "Система перегружена, попробуйте через минуту.")

print("Бот со складом запущен!")
# ==========================================
# 6. ОБРАБОТЧИК КНОПОК (CALLBACK)
# ==========================================
@bot.callback_query_handler(func=lambda call: True)
def handle_callback(call):
    # 1. Снимаем "мигание" кнопки, отвечая Телеграму, что сигнал получен
    bot.answer_callback_query(call.id)
    
    chat_id = call.message.chat.id
    
    # 2. Выдаем нужный текст в зависимости от того, какая кнопка нажата
    if call.data == 'catalog':
        bot.send_message(chat_id, "👟 Полный каталог наших моделей вы можете посмотреть в нашем профиле на Авито: https://t.me/odeshdanina")
        
    elif call.data == 'delivery':
        bot.send_message(chat_id, "🚚 Доставка:\n- СДЭК (2-4 дня)\n- Почта России (5-7 дней)\n- Самовывоз\n\nОтправляем в день заказа!")
        
    elif call.data == 'manager':
        bot.send_message(chat_id, "👨‍💼 Позвал человека! Наш менеджер подключится к диалогу с минуты на минуту.")
        # Отправляем вам (админу) уведомление о том, что клиент ждет
        bot.send_message(ADMIN_CHAT_ID, f"🚨 КЛИЕНТ ЖДЕТ ОТВЕТА ЖИВОГО МЕНЕДЖЕРА!\nChat ID: {chat_id}")
bot.infinity_polling()