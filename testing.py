with open("Testing/input.txt", "r") as f:
    data = f.read()
    data.splitlines()

    with open("Testing/output.txt", "w") as f:
        for line in data.splitlines():
            f.write(f'{line},')
            # f.write(f'"{line}",')

