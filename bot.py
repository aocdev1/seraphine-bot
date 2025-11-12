# bot.py
import discord
from discord.ext import commands, tasks
import os
import json
from datetime import datetime
import aiohttp
from io import BytesIO
from PIL import Image
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
ANNOUNCE_CHANNEL_ID = int(os.getenv("ANNOUNCE_CHANNEL_ID", "0"))   # channel untuk post quest
TAKEN_CHANNEL_ID = int(os.getenv("TAKEN_CHANNEL_ID", "0"))         # channel untuk notifikasi ditutup
DATA_FILE = "quests.json"

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)


# ----- storage helpers -----
def load_quests():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_quests(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

quests = load_quests()  # structure: { quest_id: {fields..., announce_message_id, guild_id, image_url } }


# ----- utility: parse date -----
def parse_date(s):
    """
    Try parse YYYY-MM-DD or DD-MM-YYYY or DD/MM/YYYY.
    Returns datetime.date or raises ValueError.
    """
    s = s.strip()
    fmts = ["%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"]
    for fm in fmts:
        try:
            return datetime.strptime(s, fm).date()
        except Exception:
            continue
    raise ValueError("Tanggal format harus YYYY-MM-DD atau DD-MM-YYYY atau DD/MM/YYYY")


# ----- utility: convert image to grayscale and return bytes -----
async def image_to_grayscale_bytes(url: str):
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            if resp.status != 200:
                return None
            data = await resp.read()
    img = Image.open(BytesIO(data)).convert("RGBA")
    # convert to grayscale preserving alpha -> use L for luminance then combine with alpha
    gray = Image.new("RGBA", img.size)
    lum = Image.new("L", img.size)
    lum_data = img.convert("L")
    gray = Image.merge("RGBA", (lum_data, lum_data, lum_data, img.split()[-1]))
    out_buffer = BytesIO()
    gray.save(out_buffer, format="PNG")
    out_buffer.seek(0)
    return out_buffer


# ----- on ready -----
@bot.event
async def on_ready():
    print(f"✅ Bot logged in as {bot.user} (id {bot.user.id})")
    check_quests.start()


# ----- command: !quest (interactive) -----
@bot.command(name="quest")
@commands.has_permissions(manage_guild=True)  # restrict to managers/admins; remove decorator if you want open
async def cmd_quest(ctx):
    """Interactive flow to create a quest. Manager should run this and send attachment when prompted."""
    def check_msg(m):
        return m.author == ctx.author and m.channel == ctx.channel

    questions = [
        ("Role (tag role atau role id) — contoh: @Rank3", "role"),
        ("Level (contoh: A / B / C)", "level"),
        ("Judul quest", "title"),
        ("Deskripsi singkat (boleh multiline, kirim selesai dengan Enter)", "description"),
        ("Deadline (format YYYY-MM-DD atau DD-MM-YYYY)", "deadline"),
        ("Quest akan ditutup (format YYYY-MM-DD)", "close_date"),
        ("Reward (contoh: +500 XP, 5 juta)", "reward"),
    ]

    answers = {}
    for prompt, key in questions:
        await ctx.send(prompt)
        try:
            msg = await bot.wait_for("message", check=check_msg, timeout=300)  # 5 menit timeout tiap langkah
        except Exception:
            await ctx.send("⏰ Timeout. Proses pembuatan quest dibatalkan.")
            return
        answers[key] = msg.content.strip()

    # ask for image (optional)
    await ctx.send("Silakan upload gambar quest di pesan berikut (attach file) — atau ketik 'skip' untuk tanpa gambar.")
    try:
        msg_img = await bot.wait_for("message", check=check_msg, timeout=300)
    except Exception:
        await ctx.send("⏰ Timeout. Proses dibatalkan.")
        return

    image_url = None
    if msg_img.attachments:
        image_url = msg_img.attachments[0].url
    else:
        if msg_img.content.strip().lower() != "skip":
            # maybe they sent an URL
            maybe = msg_img.content.strip()
            if maybe.startswith("http://") or maybe.startswith("https://"):
                image_url = maybe

    # parse dates
    try:
        deadline_date = parse_date(answers["deadline"])
        close_date = parse_date(answers["close_date"])
    except ValueError as e:
        await ctx.send(f"❌ Format tanggal salah: {e}")
        return

    # create quest id
    qid = str(max([int(k) for k in quests.keys()] + [0]) + 1)
    quest_obj = {
        "id": qid,
        "role": answers["role"],
        "level": answers["level"],
        "title": answers["title"],
        "description": answers["description"],
        "deadline": deadline_date.isoformat(),
        "close_date": close_date.isoformat(),
        "reward": answers["reward"],
        "status": "aktif",
        "creator_id": ctx.author.id,
        "guild_id": ctx.guild.id,
        "image_url": image_url,
        "announce_message_id": None
    }

    # build embed
    emb = discord.Embed(
        title=f"🎯 Quest #{qid}: {quest_obj['title']}",
        description=quest_obj["description"],
        color=discord.Color.green()
    )
    emb.add_field(name="Level", value=quest_obj["level"], inline=True)
    emb.add_field(name="Reward", value=quest_obj["reward"], inline=True)
    emb.add_field(name="Deadline", value=quest_obj["deadline"], inline=True)
    emb.add_field(name="Quest ditutup", value=quest_obj["close_date"], inline=True)
    emb.set_footer(text=f"Role: {quest_obj['role']} • Gunakan !ambil {qid} untuk ambil quest")
    emb.timestamp = datetime.utcnow()

    if image_url:
        emb.set_image(url=image_url)

    # send to announce channel
    ann_chan = bot.get_channel(ANNOUNCE_CHANNEL_ID) or ctx.channel
    content = f"📢 **Quest Baru!** {quest_obj['role']}"
    sent = await ann_chan.send(content, embed=emb)

    quest_obj["announce_message_id"] = sent.id
    quests[qid] = quest_obj
    save_quests(quests)

    await ctx.send(f"✅ Quest dibuat & sudah dipost ke {ann_chan.mention} (ID #{qid})")


# ----- command: !ambil <id> -----
@bot.command(name="ambil")
async def cmd_ambil(ctx, quest_id: str):
    q = quests.get(str(quest_id))
    if not q:
        await ctx.send("❌ Quest ID tidak ditemukan.")
        return
    if q["status"] != "aktif":
        await ctx.send("⚠️ Quest ini sudah ditutup atau tidak aktif.")
        return

    # optional: check role membership if role tag specified (simple contains check)
    # For robust check, you can parse role ID and check member.roles
    await ctx.send(f"✅ {ctx.author.mention} telah mengambil quest **{q['title']}**!")
    # here you may record who took it (extend q with taker list)
    takers = q.get("takers", [])
    takers.append({"user_id": ctx.author.id, "taken_at": datetime.utcnow().isoformat()})
    q["takers"] = takers
    save_quests(quests)

    # update announce embed to show first taker (simple update)
    try:
        ann_chan = bot.get_channel(ANNOUNCE_CHANNEL_ID)
        if ann_chan and q.get("announce_message_id"):
            msg = await ann_chan.fetch_message(q["announce_message_id"])
            emb = msg.embeds[0].to_dict()
            # convert to Embed to edit
            new_emb = discord.Embed.from_dict(emb)
            new_emb.add_field(name="Status", value=f"Diambil oleh: <@{ctx.author.id}>", inline=False)
            await msg.edit(embed=new_emb)
    except Exception:
        pass


# ----- background: check for closed quests -----
@tasks.loop(minutes=1)
async def check_quests():
    now_date = datetime.utcnow().date()
    changed = False
    for qid, q in list(quests.items()):
        if q["status"] == "aktif":
            close_date = datetime.fromisoformat(q["close_date"]).date()
            if now_date > close_date:
                # mark closed
                q["status"] = "ditutup"
                changed = True
                # edit announce embed: change color, add footer/status
                try:
                    ann_chan = bot.get_channel(ANNOUNCE_CHANNEL_ID)
                    if ann_chan and q.get("announce_message_id"):
                        msg = await ann_chan.fetch_message(q["announce_message_id"])
                        if msg and msg.embeds:
                            emb = msg.embeds[0]
                            new_emb = discord.Embed.from_dict(emb.to_dict())
                            new_emb.color = discord.Color.dark_grey()
                            new_emb.add_field(name="⚠️ Status", value="❌ Quest telah ditutup", inline=False)
                            new_emb.set_footer(text="Quest ditutup otomatis oleh sistem")
                            # if image exists => convert to grayscale and re-upload
                            if q.get("image_url"):
                                gray_bytes = await image_to_grayscale_bytes(q["image_url"])
                                if gray_bytes:
                                    # upload as file and set image in embed referencing attachment
                                    file = discord.File(fp=gray_bytes, filename=f"quest_{qid}_bw.png")
                                    await msg.delete()  # delete old message to avoid double images
                                    sent = await ann_chan.send(content="", embed=new_emb, file=file)
                                    q["announce_message_id"] = sent.id
                                else:
                                    await msg.edit(embed=new_emb)
                            else:
                                await msg.edit(embed=new_emb)
                except Exception:
                    pass

                # notify taken/expired channel
                try:
                    taken_chan = bot.get_channel(TAKEN_CHANNEL_ID)
                    if taken_chan:
                        await taken_chan.send(f"⚔️ Quest **{q['title']}** telah **ditutup** otomatis pada {q['close_date']}.")
                except Exception:
                    pass

    if changed:
        save_quests(quests)


# ----- simple command: list quests -----
@bot.command(name="listquest")
async def cmd_listquest(ctx):
    if not quests:
        await ctx.send("Tidak ada quest.")
        return
    embed = discord.Embed(title="Daftar Quest", color=discord.Color.blurple())
    for qid, q in quests.items():
        status = q["status"]
        embed.add_field(name=f"#{qid} — {q['title']}", value=f"Status: {status} • Close: {q['close_date']}", inline=False)
    await ctx.send(embed=embed)
    
# ----- run -----
if __name__ == "__main__":
    from keep_alive import keep_alive
    keep_alive()  # jalankan server mini Flask
    bot.run(TOKEN)

