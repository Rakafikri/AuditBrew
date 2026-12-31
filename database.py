import os
from datetime import datetime
from typing import Optional
from sqlmodel import SQLModel, Field, create_engine, Session, select, delete
from dotenv import load_dotenv

load_dotenv()
# ==================
# Konfigurasi
# ==================
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./local_dev.db")

# ==================
# Engine setup
# ==================
engine = create_engine(DATABASE_URL, echo=False)

def create_db_and_tables():
    SQLModel.metadata.create_all(engine)

def get_session():
    with Session(engine) as session:
        yield session

def hapus_semua_data():
    "Khusus dev: kosongkan semua tabel tanpa drop schema."
    with Session(engine) as s:
        s.execute(delete(Nota))
        s.execute(delete(PO))
        s.execute(delete(AuditLog))
        s.commit()

# ==================
# Model Database
# ==================
class Nota(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    waktu: str = Field(default_factory=lambda: datetime.now().strftime("%d %b %H:%M"))
    bahan: str
    supplier: str
    jumlah: float
    satuan: str
    harga_per_satuan: float
    total: float
    status: str # "Tinggi", "Normal", "Hemat"

class PO(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    nomor_po: str
    supplier: str
    jumlah: float
    total_harga: float
    status: str = Field(default="Menunggu izin") #Menunggu izin, Terkirim, Ditolak
    tanggal_dibuat: str = Field(default_factory=lambda: datetime.now().strftime("%d %b %Y"))

class AuditLog(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    waktu: str = Field(default_factory=lambda: datetime.now().strftime("%d %b %H:%M"))
    aktivitas: str
    sumber: str # "Sistem", "Agen", "Pemilik"
    detail: str
    status: str # "Terkirim", "Ditolak", "Sistem"