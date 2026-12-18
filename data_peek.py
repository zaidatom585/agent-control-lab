import duckdb

con = duckdb.connect()
row = con.execute("""
select count(*),
       min(tpep_pickup_datetime),
       max(tpep_pickup_datetime),
       count(*) filter (where tpep_pickup_datetime <  '2025-01-01'
                           or tpep_pickup_datetime >= '2025-02-01')
from 'data/yellow_2025-01.parquet'
""").fetchall()[0]

for name, value in zip(("rows", "first_pickup", "last_pickup", "outside_month"), row):
    print(f"{name:16} {value}")

print("\ncolumns:")
for c in con.execute("describe select * from 'data/yellow_2025-01.parquet'").fetchall():
    print(f"  {c[0]:26} {c[1]}")
