import csv

total = 0.0
with open("sales.csv", "r") as f:
    reader = csv.DictReader(f)
    for row in reader:
        total += float(row["price"])

with open("total.txt", "w") as f:
    f.write(f"{total:.2f}")

print(f"Total: {total}")
