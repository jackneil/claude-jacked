"""A small production module of the coverage sample run."""


def add(a, b):
    return a + b


def subtract(a, b):
    return a - b


def divide(a, b):
    if b == 0:
        raise ZeroDivisionError("b is zero")
    quotient = a / b
    return quotient
