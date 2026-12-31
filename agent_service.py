import os
import json
import re
import httpx
from openai import AsyncOpenAI
from sqlalchemy import text
from sqlmodel import Session, select

from database import AuditLog, Nota, PO, engine

# konfigurasi
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://localhost:1234/v1")
LLM_API_KEY = os.getenv("LLM_API_KEY", "lm-studio")
LLM_MODEL = os.getenv("LLM_MODEL", "qwen/qwen3.5-9b")
LMSTUDIO_NATIVE = os.getenv("LMSTUDIO_NATIVE", "1") == "1"  # "0" saat prod

client = AsyncOpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY)

SKEMA_DB = """
nota(id, waktu, bahan, supplier, jumlah, satuan, harga_per_satuan, total, status)
po(id, nomor_po, supplier, jumlah, total_harga, status, tanggal_dibuat)
auditlog(id, waktu, aktivitas, sumber, detail, status)
""".strip()


async def _panggil_llm(prompt: str, system: str, temperature: float = 0.1) -> str:
    """Dev: native REST LM Studio (reasoning off, workaround bug Qwen3.5). Prod: OpenAI-compat."""
    if LMSTUDIO_NATIVE:
        async with httpx.AsyncClient(timeout=180) as h:
            r = await h.post(
                LLM_BASE_URL.rstrip("/").removesuffix("/v1") + "/api/v1/chat",
                json={
                    "model": LLM_MODEL,
                    "input": prompt,
                    "system_prompt": system,
                    "temperature": temperature,
                    "reasoning": "off",
                    "stream": False,
                    "store": False,
                },
            )
            r.raise_for_status()
            return "".join(
                i.get("content") or i.get("text") or ""
                for i in r.json().get("output", [])
                if i.get("type") in ("message", "text")
            )
    resp = await client.chat.completions.create(
        model=LLM_MODEL,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        temperature=temperature,
        presence_penalty=0,
    )
    return resp.choices[0].message.content or ""


def _parse_json(raw: str) -> dict:
    s = raw.strip()
    if s.startswith("```"):
        s = s.strip("`")
        if s.startswith("json"):
            s = s[4:]
    awal, akhir = s.find("{"), s.rfind("}")
    if awal == -1 or akhir == -1:
        raise ValueError(f"LLM tidak mengembalikan JSON: {raw[:200]}")
    return json.loads(s[awal : akhir + 1])


def _angka(v) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[^\d.,-]", "", str(v))
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", s):  # format ribuan "165.000"
        s = s.replace(".", "")
    return float(s.replace(",", "."))


# 1. ekstraksi nota
async def ekstrak_nota_ai(teks_input: str) -> dict:
    prompt = (
        "Ekstrak satu baris nota belanja ini jadi JSON dengan key: "
        "bahan (string), supplier (string), jumlah (number), harga_per_satuan (number). "
        "harga_per_satuan = harga per kg/L, bukan total. "
        f'Teks: "{teks_input}"'
    )
    data = _parse_json(await _panggil_llm(prompt, "Kamu extractor data. Balas HANYA JSON valid."))
    return {
        "bahan": str(data.get("bahan", "")).strip(),
        "supplier": str(data.get("supplier", "")).strip(),
        "jumlah": _angka(data.get("jumlah", 0)),
        "harga_per_satuan": _angka(data.get("harga_per_satuan", 0)),
    }


# 2. deteksi anomali harga
def deteksi_anomali_harga(bahan: str, harga_baru: float, ambang_pct: float = 15.0) -> dict:
    with Session(engine) as s:
        riwayat = s.exec(select(Nota).where(Nota.bahan.ilike(f"%{bahan}%")).order_by(Nota.id)).all()
    if not riwayat:
        return {"anomali": False, "pesan": "Belum ada riwayat harga untuk bahan ini."}
    baseline = riwayat[0].harga_per_satuan
    naik_pct = (harga_baru - baseline) / baseline * 100
    anomali = naik_pct > ambang_pct
    return {
        "anomali": anomali,
        "baseline": baseline,
        "kenaikan_pct": round(naik_pct, 1),
        "pesan": (
            f"Harga {bahan} naik {naik_pct:.1f}% dari baseline {baseline:,.0f}."
            if anomali
            else f"Harga {bahan} masih wajar vs baseline {baseline:,.0f}."
        ),
    }


# 3. draf po + keputusan pemilik (human in the loop)
def catat_log(aktivitas: str, sumber: str, detail: str, status: str = "Sistem") -> None:
    with Session(engine) as s:
        s.add(AuditLog(aktivitas=aktivitas, sumber=sumber, detail=detail, status=status))
        s.commit()


def buat_draf_po(bahan: str, supplier: str, jumlah: float, harga_satuan: float, ongkir: float = 0) -> PO:
    """Agen hanya menyiapkan draf. Tidak ada pengiriman sebelum pemilik setuju."""
    with Session(engine) as s:
        n = len(s.exec(select(PO)).all()) + 1
        po = PO(
            nomor_po=f"PO-{bahan.split()[0].upper()[:4]}-{n:03d}",
            supplier=supplier,
            jumlah=jumlah,
            total_harga=jumlah * harga_satuan + ongkir,
            status="Menunggu izin",
        )
        s.add(po)
        s.commit()
        s.refresh(po)
    catat_log(f"Draf {po.nomor_po} dibuat ({jumlah:g} kg {bahan})", "Agen",
              f"{supplier} · total {po.total_harga:,.0f}", "Menunggu izin")
    return po


def putuskan_po(po_id: int, setuju: bool, kanal: str = "Email demo") -> PO | None:
    with Session(engine) as s:
        po = s.get(PO, po_id)
        if po is None or po.status != "Menunggu izin":
            return None
        po.status = "Terkirim (simulasi)" if setuju else "Ditolak"
        s.add(po)
        s.commit()
        s.refresh(po)
    catat_log(f"{po.nomor_po} · {po.jumlah:g} kg", kanal if setuju else "Pemilik",
              f"Total {po.total_harga:,.0f}", "Terkirim" if setuju else "Ditolak")
    return po


# 4. text-to-sql (tanya data)
_BAHAYA = re.compile(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY)\b", re.I)


def _katalog_nilai() -> str:
    """Nilai distinct bahan/supplier biar LLM matching fuzzy & bisa tanya balik."""
    try:
        with Session(engine) as s:
            bahan = [r[0] for r in s.exec(text("SELECT DISTINCT bahan FROM nota LIMIT 20"))]
            sup = [r[0] for r in s.exec(text("SELECT DISTINCT supplier FROM nota LIMIT 20"))]
    except Exception:
        return "(gagal baca katalog)"
    if not bahan and not sup:
        return "(database masih kosong)"
    return f"bahan: {bahan}\nsupplier: {sup}"


def _bersih_sql(raw: str) -> str:
    s = raw.strip().strip("`")
    if s.lower().startswith("sql"):
        s = s[3:]
    return s.strip().rstrip(";").strip()


async def tanya_data_database(pertanyaan: str, konteks: str = "") -> str:
    katalog = _katalog_nilai()
    system = (
        "Kamu agen data UMKM. Balas HANYA satu dari dua format:\n"
        "SQL: <query SELECT tunggal>\n"
        "TANYA: <pertanyaan klarifikasi singkat ke user>\n"
        "Aturan SQL: hanya SELECT; filter teks WAJIB LOWER(kolom) LIKE LOWER('%kata%') "
        "agar tidak case-sensitive; pakai nilai persis dari katalog bila cocok; "
        "bila pertanyaan ambigu (mis. 'kopi' padahal ada beberapa jenis), balas TANYA."
    )
    umpan = (
        f"Skema:\n{SKEMA_DB}\nNilai tersedia di DB:\n{katalog}\n"
        f"Konteks percakapan sebelumnya:\n{konteks or '-'}\n"
        f"Pertanyaan user: {pertanyaan}"
    )
    for _ in range(3):
        keluar = (await _panggil_llm(umpan, system, temperature=0.0)).strip()
        if keluar.upper().startswith("TANYA:"):
            return keluar[6:].strip()
        sql = _bersih_sql(keluar)
        if not sql.lower().startswith("select") or _BAHAYA.search(sql) or ";" in sql:
            return "Maaf, saya hanya bisa menjawab pertanyaan baca-data (SELECT)."
        if "limit" not in sql.lower():
            sql += " LIMIT 50"
        try:
            with Session(engine) as s:
                rows = s.exec(text(sql)).fetchall()
            data = [dict(r._mapping) for r in rows]
        except Exception as e:
            umpan = f"Query gagal: {e}\nQuery: {sql}\nPerbaiki (SQL:) atau tanya user (TANYA:)."
            continue
        if data:
            return await _panggil_llm(
                f"Pertanyaan user: {pertanyaan}\nHasil query (JSON): {json.dumps(data, default=str)}\n"
                "Jawab singkat, padat, bahasa Indonesia. Format Rupiah untuk uang.",
                "Kamu analis data UMKM. Jawab hanya berdasarkan data yang diberikan.",
                temperature=0.3,
            )
        umpan = (
            f"Query sebelumnya: {sql}\nHasil: 0 baris.\nNilai tersedia di DB:\n{katalog}\n"
            f"Pertanyaan user: {pertanyaan}\nKonteks:\n{konteks or '-'}\n"
            "Coba query lain yang lebih longgar (SQL:), atau jika ambigu/tidak ada, "
            "tanya user pilihan yang tersedia (TANYA:)."
        )
    return f"Belum ketemu setelah beberapa percobaan. Data yang tersedia: {katalog}"