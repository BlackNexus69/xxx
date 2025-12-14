import logging
import sqlite3
import requests
import asyncio
import os
import aiohttp
import time
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes, MessageHandler, filters
from datetime import datetime, timedelta
import json
from collections import defaultdict

# Configure logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Configuration
BOT_TOKEN = "7216255079:AAHJTUW43XNPAT4oHtUctVSj27KPD7rGH_U"
API_URL = "http://206.189.214.238:8080/search"
GROUP_ID = -1002740434382
ADMIN_CHAT_ID = 8005797405
OWNER_USERNAME = "Nexusxroot"
WHITELISTED_GROUPS = [-1002740434382]
ADMINS = [8005797405]

# Rate limiting configuration
RATE_LIMIT_FREE = 60  # 60 seconds between free searches per user
RATE_LIMIT_PREMIUM = 10  # 10 seconds between premium searches per user
user_last_search = {}  # Track last search time per user

# Database setup
class Database:
    def __init__(self):
        self.conn = sqlite3.connect('osint_bot.db', check_same_thread=False)
        self.create_tables()
    
    def create_tables(self):
        cursor = self.conn.cursor()
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                is_premium INTEGER DEFAULT 0,
                points INTEGER DEFAULT 0,
                searches_today INTEGER DEFAULT 0,
                last_search_date TEXT,
                join_date TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS whitelisted_groups (
                group_id INTEGER PRIMARY KEY,
                group_name TEXT,
                added_by INTEGER,
                added_date TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS search_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                keyword TEXT,
                results_count INTEGER,
                search_date TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                added_by INTEGER,
                added_date TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS rate_limits (
                user_id INTEGER PRIMARY KEY,
                last_search_time REAL,
                search_count INTEGER DEFAULT 0,
                reset_time TEXT
            )
        ''')
        
        self.conn.commit()
    
    def add_user(self, user_id, username):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT OR IGNORE INTO users (user_id, username) 
            VALUES (?, ?)
        ''', (user_id, username))
        self.conn.commit()
    
    def get_user(self, user_id):
        cursor = self.conn.cursor()
        cursor.execute('SELECT * FROM users WHERE user_id = ?', (user_id,))
        return cursor.fetchone()
    
    def update_user_search(self, user_id):
        cursor = self.conn.cursor()
        today = datetime.now().date().isoformat()
        
        user = self.get_user(user_id)
        if user:
            last_search_date = user[5] if user[5] else None
            
            if last_search_date == today:
                cursor.execute('''
                    UPDATE users 
                    SET searches_today = searches_today + 1 
                    WHERE user_id = ?
                ''', (user_id,))
            else:
                cursor.execute('''
                    UPDATE users 
                    SET searches_today = 1, last_search_date = ? 
                    WHERE user_id = ?
                ''', (today, user_id))
            
            self.conn.commit()
    
    def get_today_searches(self, user_id):
        cursor = self.conn.cursor()
        cursor.execute('SELECT searches_today FROM users WHERE user_id = ?', (user_id,))
        result = cursor.fetchone()
        return result[0] if result else 0
    
    def add_whitelisted_group(self, group_id, group_name, added_by):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT OR REPLACE INTO whitelisted_groups (group_id, group_name, added_by)
            VALUES (?, ?, ?)
        ''', (group_id, group_name, added_by))
        self.conn.commit()
    
    def get_whitelisted_groups(self):
        cursor = self.conn.cursor()
        cursor.execute('SELECT * FROM whitelisted_groups')
        return cursor.fetchall()
    
    def is_group_whitelisted(self, group_id):
        cursor = self.conn.cursor()
        cursor.execute('SELECT 1 FROM whitelisted_groups WHERE group_id = ?', (group_id,))
        return cursor.fetchone() is not None
    
    def add_search_history(self, user_id, keyword, results_count):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT INTO search_history (user_id, keyword, results_count)
            VALUES (?, ?, ?)
        ''', (user_id, keyword, results_count))
        self.conn.commit()
    
    def add_paid_user(self, user_id, points):
        cursor = self.conn.cursor()
        cursor.execute('''
            UPDATE users 
            SET is_premium = 1, points = points + ? 
            WHERE user_id = ?
        ''', (points, user_id))
        self.conn.commit()
    
    def add_admin(self, user_id, username, added_by):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT OR REPLACE INTO admins (user_id, username, added_by)
            VALUES (?, ?, ?)
        ''', (user_id, username, added_by))
        self.conn.commit()
    
    def get_admins(self):
        cursor = self.conn.cursor()
        cursor.execute('SELECT * FROM admins')
        return cursor.fetchall()
    
    def is_admin(self, user_id):
        cursor = self.conn.cursor()
        cursor.execute('SELECT 1 FROM admins WHERE user_id = ?', (user_id,))
        return cursor.fetchone() is not None
    
    def check_rate_limit(self, user_id, is_premium=False):
        cursor = self.conn.cursor()
        cursor.execute('SELECT last_search_time FROM rate_limits WHERE user_id = ?', (user_id,))
        result = cursor.fetchone()
        
        current_time = time.time()
        
        if result and result[0]:
            last_search = result[0]
            time_diff = current_time - last_search
            
            if is_premium:
                if time_diff < RATE_LIMIT_PREMIUM:
                    remaining = RATE_LIMIT_PREMIUM - time_diff
                    return False, remaining
            else:
                if time_diff < RATE_LIMIT_FREE:
                    remaining = RATE_LIMIT_FREE - time_diff
                    return False, remaining
        
        # Update last search time
        cursor.execute('''
            INSERT OR REPLACE INTO rate_limits (user_id, last_search_time)
            VALUES (?, ?)
        ''', (user_id, current_time))
        self.conn.commit()
        
        return True, 0

# Initialize database
db = Database()

# Add default admin
db.add_admin(ADMIN_CHAT_ID, "Owner", ADMIN_CHAT_ID)

class APIClient:
    @staticmethod
    async def search_keyword_async(keyword):
        """Async API call with timeout handling"""
        try:
            timeout = aiohttp.ClientTimeout(total=45)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(f"{API_URL}?url={keyword}") as response:
                    if response.status == 200:
                        data = await response.json()
                        return data
                    else:
                        logger.error(f"API returned status: {response.status}")
                        return None
        except asyncio.TimeoutError:
            logger.error("API request timed out")
            return None
        except aiohttp.ClientError as e:
            logger.error(f"API Client Error: {e}")
            return None
        except Exception as e:
            logger.error(f"API Error: {e}")
            return None
    
    @staticmethod
    def search_keyword_sync(keyword):
        """Sync API call with retry mechanism"""
        try:
            response = requests.get(f"{API_URL}?url={keyword}", timeout=30)
            if response.status_code == 200:
                return response.json()
            else:
                logger.error(f"API returned status: {response.status_code}")
                return None
        except requests.exceptions.Timeout:
            logger.error("API request timed out")
            return None
        except requests.exceptions.RequestException as e:
            logger.error(f"API Request Error: {e}")
            return None
        except Exception as e:
            logger.error(f"API Error: {e}")
            return None

def create_text_file(data, keyword, is_premium=False):
    """Create a text file with search results"""
    if not data or 'data' not in data:
        return None
    
    results = data['data']
    
    if not is_premium and len(results) > 10:
        results = results[:10]
    
    filename = f"logzilla_{keyword.replace(' ', '_')}_{datetime.now().strftime('%H%M%S')}.txt"
    
    with open(filename, 'w', encoding='utf-8') as f:
        f.write(f"LOGZILLA RESULTS\n")
        f.write(f"Search Query: {keyword}\n")
        f.write(f"Search Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"Results Count: {len(results)}\n")
        f.write(f"User Type: {'PREMIUM' if is_premium else 'FREE'}\n")
        f.write("=" * 50 + "\n\n")
        
        for i, result in enumerate(results, 1):
            url = result.get('URL', 'N/A')
            username = result.get('Username', 'N/A')
            password = result.get('Password', 'N/A')
            
            f.write(f"RESULT {i}:\n")
            f.write(f"URL: {url}\n")
            f.write(f"Username: {username}\n")
            f.write(f"Password: {password}\n")
            f.write("-" * 30 + "\n")
        
        f.write(f"\nTotal accounts found: {len(results)}\n")
    
    return filename

def format_caption(data, keyword, is_premium=False):
    """Format caption for the text file"""
    if not data or 'data' not in data:
        return "No logs found"
    
    results = data['data']
    total_results = len(results)
    display_results = min(10, total_results) if not is_premium else total_results
    
    caption = f"Search: {keyword}\n"
    caption += f"Type: {'Premium' if is_premium else 'Free'}\n"
    caption += f"Results: {display_results}/{total_results}\n\n"
    
    if not is_premium and total_results > 10:
        caption += f"Total accounts found: 10\n"
        caption += f"Note: Free users limited to 10 results. Total available: {total_results}\n"
        caption += "Upgrade to premium for full results using /premium"
    else:
        caption += f"Total accounts found: {total_results}\n"
        caption += "Full results delivered"
    
    caption += f"\n\nBot: LOGZILLA\nTime: {datetime.now().strftime('%I:%M %p')}"
    
    return caption

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    username = update.effective_user.username
    
    db.add_user(user_id, username)
    
    welcome_text = f"""
LOGZILLA
Advanced OSINT Search Bot

Developed by: {OWNER_USERNAME}

Available Commands:
/free <keyword> - Free search (10 results max, 1 search per minute)
/paid <keyword> - Premium full results search (1 search per 10 seconds)
/myplan - Check your current plan
/premium - Premium features information
/stats - Your usage statistics
/help - Show help message

Admin Commands:
/admin - Admin control panel
/whitelist - Manage whitelisted groups
/addgroup <group_id> - Add whitelisted group
/addadmin <user_id> - Add new admin
/addpaid <points> <chat_id> - Add premium user

Examples:
/free example.com
/free facebook.com
/paid instagram (premium only)

Rate Limits:
- Free: 1 search per minute
- Premium: 1 search per 10 seconds
- Daily: 5 searches for free users
"""
    
    await update.message.reply_text(welcome_text)

async def free_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    
    if chat_id < 0 and not db.is_group_whitelisted(chat_id):
        await update.message.reply_text("This group is not whitelisted for using this bot.")
        return
    
    if not context.args:
        await update.message.reply_text("Please provide a keyword. Usage: /free example.com")
        return
    
    keyword = ' '.join(context.args)
    
    user = db.get_user(user_id)
    is_premium = user[2] if user else False
    
    # Check rate limit
    allowed, remaining = db.check_rate_limit(user_id, is_premium)
    if not allowed:
        if is_premium:
            await update.message.reply_text(f"Premium rate limit: Please wait {int(remaining)} seconds before searching again.")
        else:
            await update.message.reply_text(f"Free rate limit: Please wait {int(remaining)} seconds before searching again.")
        return
    
    if not is_premium:
        today_searches = db.get_today_searches(user_id)
        if today_searches >= 5:
            await update.message.reply_text(
                "Daily search limit reached!\n\n"
                "Free users are limited to 5 searches per day.\n"
                "Upgrade to premium for unlimited searches!\n"
                "Type /premium for details"
            )
            return
    
    # Send initial message
    search_msg = await update.message.reply_text("Searching database... This may take some time. Please wait.")
    
    try:
        # Show typing action
        await context.bot.send_chat_action(chat_id=chat_id, action="typing")
        
        # Try async API call first
        results = await APIClient.search_keyword_async(keyword)
        
        if results is None:
            # If async fails, try sync
            await search_msg.edit_text("Still searching... Please be patient.")
            results = APIClient.search_keyword_sync(keyword)
        
        if results is None:
            await search_msg.edit_text("No logs found or API is currently unavailable. Please try again later.")
            return
        
        if not results.get('data'):
            await search_msg.edit_text("No logs found for the given keyword.")
            return
        
        # Update user search count
        db.update_user_search(user_id)
        db.add_search_history(user_id, keyword, len(results.get('data', [])))
        
        # Create text file
        text_file = create_text_file(results, keyword, is_premium)
        
        if text_file:
            caption = format_caption(results, keyword, is_premium)
            
            with open(text_file, 'rb') as file:
                await update.message.reply_document(
                    document=file,
                    filename=os.path.basename(text_file),
                    caption=caption
                )
            # Clean up file
            os.remove(text_file)
            await search_msg.delete()
        else:
            await search_msg.edit_text("Error creating results file.")
            
    except Exception as e:
        logger.error(f"Search error: {e}")
        await search_msg.edit_text("No logs found or API error. Please try again later.")

async def paid_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    
    if chat_id < 0 and not db.is_group_whitelisted(chat_id):
        await update.message.reply_text("This group is not whitelisted for using this bot.")
        return
    
    if not context.args:
        await update.message.reply_text("Please provide a keyword. Usage: /paid example.com")
        return
    
    user = db.get_user(user_id)
    is_premium = user[2] if user else False
    
    if not is_premium:
        await update.message.reply_text(
            "Premium feature only!\n\n"
            "This command is available for premium users only.\n"
            "Type /premium for upgrade information."
        )
        return
    
    # Check rate limit for premium users
    allowed, remaining = db.check_rate_limit(user_id, True)
    if not allowed:
        await update.message.reply_text(f"Premium rate limit: Please wait {int(remaining)} seconds before searching again.")
        return
    
    keyword = ' '.join(context.args)
    
    search_msg = await update.message.reply_text("Premium search in progress... Please wait.")
    
    try:
        await context.bot.send_chat_action(chat_id=chat_id, action="typing")
        
        # Try async API call first
        results = await APIClient.search_keyword_async(keyword)
        
        if results is None:
            # If async fails, try sync
            await search_msg.edit_text("Still processing premium search...")
            results = APIClient.search_keyword_sync(keyword)
        
        if results is None:
            await search_msg.edit_text("No logs found or API is currently unavailable. Please try again later.")
            return
        
        if not results.get('data'):
            await search_msg.edit_text("No logs found for the given keyword.")
            return
        
        db.update_user_search(user_id)
        db.add_search_history(user_id, keyword, len(results.get('data', [])))
        
        # Create premium text file
        text_file = create_text_file(results, keyword, True)
        
        if text_file:
            caption = format_caption(results, keyword, True)
            
            with open(text_file, 'rb') as file:
                await update.message.reply_document(
                    document=file,
                    filename=os.path.basename(text_file),
                    caption=caption
                )
            os.remove(text_file)
            await search_msg.delete()
        else:
            await search_msg.edit_text("Error creating results file.")
            
    except Exception as e:
        logger.error(f"Paid search error: {e}")
        await search_msg.edit_text("No logs found or API error. Please try again later.")

async def url_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Alias for free search for backward compatibility"""
    await free_search(update, context)

async def myplan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user = db.get_user(user_id)
    
    if not user:
        await update.message.reply_text("User not found.")
        return
    
    today_searches = db.get_today_searches(user_id)
    user_type = "Premium" if user[2] else "Free"
    points = user[3]
    
    plan_text = f"""
LOGZILLA - Your Current Plan

Account Type: {user_type}
Points Balance: {points}
Searches Today: {today_searches}/5
Join Date: {user[6]}

Rate Limits:
Free Users:
- 1 search per minute
- 5 searches per day
- Maximum 10 results per search

Premium Users:
- 1 search per 10 seconds
- Unlimited daily searches
- Full results (no limits)
- Priority API access

Upgrade to premium: /premium
"""
    
    await update.message.reply_text(plan_text)

async def premium_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    premium_text = f"""
LOGZILLA Premium Features

Benefits:
- Unlimited daily searches
- Full results (not limited to 10)
- Access to /paid command for complete data
- Priority API access (1 search per 10 seconds)
- Advanced search capabilities
- Text file downloads for all searches

Rate Limits Comparison:
- Free: 1 search per minute, 5 per day, 10 results max
- Premium: 1 search per 10 seconds, unlimited per day, all results

Pricing and Upgrade:
Contact {OWNER_USERNAME} for premium pricing and activation.

Commands:
/free <keyword> - Free search with limits
/paid <keyword> - Premium full data search
/myplan - Check your current status
"""
    
    await update.message.reply_text(premium_text)

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user = db.get_user(user_id)
    
    if not user:
        await update.message.reply_text("User not found.")
        return
    
    today_searches = db.get_today_searches(user_id)
    user_type = "Premium" if user[2] else "Free"
    points = user[3]
    
    stats_text = f"""
LOGZILLA - Your Statistics

Account Type: {user_type}
Points Balance: {points}
Searches Today: {today_searches}/5
Join Date: {user[6]}

Rate Limits:
- Free: 1 search per minute, 5 per day, 10 results
- Premium: 1 search per 10 seconds, unlimited, all results
- File Download: Available for all searches

Next Reset: Tomorrow 00:00 UTC
"""
    
    await update.message.reply_text(stats_text)

# [Rest of admin commands remain the same...]
# admin_panel, add_group, add_admin, admin_whitelist, add_paid_user, button_handler, help_command

async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    
    if user_id not in ADMINS and not db.is_admin(user_id):
        await update.message.reply_text("Access denied. Admin only.")
        return
    
    keyboard = [
        [InlineKeyboardButton("System Stats", callback_data="admin_stats")],
        [InlineKeyboardButton("User Management", callback_data="admin_users")],
        [InlineKeyboardButton("Whitelist Groups", callback_data="admin_whitelist")],
        [InlineKeyboardButton("Admin List", callback_data="admin_list")],
        [InlineKeyboardButton("Search Analytics", callback_data="admin_analytics")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(
        "LOGZILLA Admin Panel\nSelect an option:",
        reply_markup=reply_markup
    )

async def add_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    
    if user_id not in ADMINS and not db.is_admin(user_id):
        await update.message.reply_text("Access denied. Admin only.")
        return
    
    if not context.args:
        await update.message.reply_text("Usage: /addgroup <group_id>")
        return
    
    try:
        group_id = int(context.args[0])
        group_name = " ".join(context.args[1:]) if len(context.args) > 1 else f"Group_{group_id}"
        
        db.add_whitelisted_group(group_id, group_name, user_id)
        
        await update.message.reply_text(
            f"Group added to whitelist!\n"
            f"Group ID: {group_id}\n"
            f"Group Name: {group_name}\n"
            f"Added by: {user_id}"
        )
        
    except ValueError:
        await update.message.reply_text("Invalid group ID format.")

async def add_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    
    if user_id not in ADMINS:
        await update.message.reply_text("Access denied. Owner only.")
        return
    
    if not context.args:
        await update.message.reply_text("Usage: /addadmin <user_id>")
        return
    
    try:
        new_admin_id = int(context.args[0])
        username = " ".join(context.args[1:]) if len(context.args) > 1 else f"User_{new_admin_id}"
        
        db.add_admin(new_admin_id, username, user_id)
        
        await update.message.reply_text(
            f"New admin added!\n"
            f"User ID: {new_admin_id}\n"
            f"Username: {username}\n"
            f"Added by: {user_id}"
        )
        
        try:
            await context.bot.send_message(
                chat_id=new_admin_id,
                text=f"Congratulations!\n\nYou have been promoted to admin in LOGZILLA!\n"
                     f"You now have access to admin commands and panel."
            )
        except:
            pass
            
    except ValueError:
        await update.message.reply_text("Invalid user ID format.")

async def admin_whitelist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    
    if user_id not in ADMINS and not db.is_admin(user_id):
        await update.message.reply_text("Access denied. Admin only.")
        return
    
    groups = db.get_whitelisted_groups()
    
    if not groups:
        await update.message.reply_text("No whitelisted groups.")
        return
    
    groups_text = "Whitelisted Groups\n\n"
    for group in groups:
        groups_text += f"Group ID: {group[0]}\n"
        groups_text += f"Name: {group[1]}\n"
        groups_text += f"Added by: {group[2]}\n"
        groups_text += f"Date: {group[3]}\n\n"
    
    await update.message.reply_text(groups_text)

async def add_paid_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    
    if user_id not in ADMINS and not db.is_admin(user_id):
        await update.message.reply_text("Access denied. Admin only.")
        return
    
    if len(context.args) != 2:
        await update.message.reply_text("Usage: /addpaid <points> <chat_id>")
        return
    
    try:
        points = int(context.args[0])
        target_chat_id = int(context.args[1])
        
        db.add_paid_user(target_chat_id, points)
        
        await update.message.reply_text(
            f"Premium access added!\n"
            f"User: {target_chat_id}\n"
            f"Points: {points}\n"
            f"Status: Premium Activated"
        )
        
        try:
            await context.bot.send_message(
                chat_id=target_chat_id,
                text=f"Congratulations!\n\nYou've been upgraded to Premium in LOGZILLA!\n"
                     f"Added points: {points}\n"
                     f"You now have unlimited searches and full results access!"
            )
        except:
            pass
            
    except ValueError:
        await update.message.reply_text("Invalid points or chat ID format.")

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    user_id = query.from_user.id
    
    if user_id not in ADMINS and not db.is_admin(user_id):
        await query.edit_message_text("Access denied.")
        return
    
    data = query.data
    
    if data == "admin_stats":
        total_users = len([db.get_user(user[0]) for user in db.conn.cursor().execute('SELECT user_id FROM users').fetchall()])
        premium_users = len([user for user in db.conn.cursor().execute('SELECT user_id FROM users WHERE is_premium = 1').fetchall()])
        total_searches = db.conn.cursor().execute('SELECT COUNT(*) FROM search_history').fetchone()[0]
        
        stats_text = f"""
LOGZILLA System Statistics

Users:
Total Users: {total_users}
Premium Users: {premium_users}
Free Users: {total_users - premium_users}

Activity:
Total Searches: {total_searches}
API Status: Online

Whitelisted Groups: {len(db.get_whitelisted_groups())}
Admins: {len(db.get_admins())}

Rate Limits:
Free: 1 search per minute
Premium: 1 search per 10 seconds

Bot Owner: {OWNER_USERNAME}
"""
        await query.edit_message_text(stats_text)
    
    elif data == "admin_users":
        users = db.conn.cursor().execute('SELECT user_id, username, is_premium, points FROM users LIMIT 50').fetchall()
        
        users_text = "Recent Users (Last 50)\n\n"
        for user in users:
            status = "Premium" if user[2] else "Free"
            users_text += f"{status} User: {user[1] or 'No username'} (ID: {user[0]})\n"
            users_text += f"Points: {user[3]}\n\n"
        
        await query.edit_message_text(users_text)
    
    elif data == "admin_whitelist":
        groups = db.get_whitelisted_groups()
        groups_text = "Whitelisted Groups\n\n"
        for group in groups:
            groups_text += f"ID: {group[0]} - {group[1]}\n"
        
        await query.edit_message_text(groups_text)
    
    elif data == "admin_list":
        admins = db.get_admins()
        admins_text = "Admin List\n\n"
        for admin in admins:
            admins_text += f"ID: {admin[0]} - {admin[1]}\n"
            admins_text += f"Added by: {admin[2]}\n"
            admins_text += f"Date: {admin[3]}\n\n"
        
        await query.edit_message_text(admins_text)
    
    elif data == "admin_analytics":
        today = datetime.now().date().isoformat()
        today_searches = db.conn.cursor().execute(
            'SELECT COUNT(*) FROM search_history WHERE DATE(search_date) = ?', 
            (today,)
        ).fetchone()[0]
        
        popular_searches = db.conn.cursor().execute(
            'SELECT keyword, COUNT(*) as count FROM search_history GROUP BY keyword ORDER BY count DESC LIMIT 10'
        ).fetchall()
        
        analytics_text = f"""
Search Analytics

Today's Activity:
Searches: {today_searches}

Popular Keywords:
"""
        for search in popular_searches:
            analytics_text += f"{search[0]}: {search[1]} searches\n"
        
        await query.edit_message_text(analytics_text)

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    help_text = f"""
LOGZILLA Help Guide

Basic Commands:
/free <keyword> - Free search with text file download
/paid <keyword> - Premium full data search with text file
/myplan - Check your current plan and limits
/premium - Premium features information
/stats - Your usage statistics
/help - Show this help message

Rate Limits:
- Free Users: 1 search per minute, 5 per day, 10 results max
- Premium Users: 1 search per 10 seconds, unlimited, all results

Admin Commands:
/admin - Admin control panel
/whitelist - View whitelisted groups
/addgroup <group_id> - Add whitelisted group
/addadmin <user_id> - Add new admin
/addpaid <points> <chat_id> - Add premium user

Examples:
/free example.com
/free facebook.com
/paid instagram (premium only)

Support:
Contact {OWNER_USERNAME} for assistance.
"""
    
    await update.message.reply_text(help_text)

async def error_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    logger.error(f"Exception while handling an update: {context.error}")

def main():
    application = Application.builder().token(BOT_TOKEN).build()
    
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("free", free_search))
    application.add_handler(CommandHandler("paid", paid_search))
    application.add_handler(CommandHandler("url", url_search))
    application.add_handler(CommandHandler("myplan", myplan))
    application.add_handler(CommandHandler("premium", premium_info))
    application.add_handler(CommandHandler("stats", stats))
    application.add_handler(CommandHandler("admin", admin_panel))
    application.add_handler(CommandHandler("whitelist", admin_whitelist))
    application.add_handler(CommandHandler("addgroup", add_group))
    application.add_handler(CommandHandler("addadmin", add_admin))
    application.add_handler(CommandHandler("addpaid", add_paid_user))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CallbackQueryHandler(button_handler))
    application.add_error_handler(error_handler)
    
    print("LOGZILLA Bot is running...")
    application.run_polling()

if __name__ == '__main__':
    main()
