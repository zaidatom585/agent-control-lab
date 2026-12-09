# squares.py
lines = [str(i**2) for i in range(1, 11)]
output = "\n".join(lines) + "\n"

# Print to stdout
print(output, end="")

# Write to squares.txt
with open("squares.txt", "w") as f:
    f.write(output)
