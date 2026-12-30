from database import engine, create_db_and_tables
from sqlalchemy import text

try:
    with engine.connect() as conn:
        result = conn.execute(text("SELECT current_database()"))
        print(f"Database: {result.scalar()}")
        
    create_db_and_tables()
    print("Tabel berhasil dibuat!")
except Exception as e:
    print(f"Gagal: {e}")