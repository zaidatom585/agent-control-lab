import duckdb
con = duckdb.connect()
D = "data/yellow_2025-01.parquet"
base = ("fare_amount + extra + mta_tax + tip_amount + tolls_amount + improvement_surcharge"
        " + coalesce(congestion_surcharge,0) + coalesce(Airport_fee,0)")
for label, expr in (("with cbd fee", base + " + coalesce(cbd_congestion_fee,0)"),
                    ("without cbd fee", base)):
    n = con.execute(f"select count(*) from '{D}' where payment_type = 1 "
                    f"and abs(total_amount - ({expr})) > 0.01").fetchall()[0][0]
    print(f"  {label:16} mismatches {n:>8,}")
print()
for q, label in (("select min(cbd_congestion_fee), max(cbd_congestion_fee), "
                  "count(*) filter (where cbd_congestion_fee <> 0) from '" + D + "'",
                  "cbd fee  min/max/nonzero"),
                 ("select count(*) filter (where passenger_count is null), "
                  "count(*) filter (where passenger_count = 0) from '" + D + "'",
                  "passengers null / zero")):
    print(f"  {label:26} {con.execute(q).fetchall()[0]}")
