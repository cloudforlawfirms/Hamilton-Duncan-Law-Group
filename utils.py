def file_to_list(filename):
    with open(filename, "r") as f:
        # Using f.readlines() grabs all lines at once
        lines = [line.strip() for line in f.readlines()]
        return lines


def file_to_int_list(filename):
    with open(filename, "r") as f:
        # We convert each line to an integer while reading
        return [int(line.strip()) for line in f.readlines()]