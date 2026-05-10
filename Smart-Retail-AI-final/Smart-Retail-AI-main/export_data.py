import sqlite3
import pandas as pd

# Correct database path
conn = sqlite3.connect("data/store.db")

# Tables you want to export
tables = ["products", "orders", "reviews"]

for table in tables:
    try:
        df = pd.read_sql_query(f"SELECT * FROM {table}", conn)

        # Export CSV
        df.to_csv(f"{table}.csv", index=False)

        print(f"{table}.csv exported successfully!")

    except Exception as e:
        print(f"Error exporting {table}: {e}")

conn.close()

print("Done!")