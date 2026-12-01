import re

def clean(value, label, maximum=1000, minimum=1):
    if not isinstance(value, str):
        raise ValueError(f'{label}: ожидается текст')
    value = value.strip()
    if not minimum <= len(value) <= maximum:
        raise ValueError(f'{label}: длина должна быть от {minimum} до {maximum} символов')
    return value

def phone(value):
    value = clean(value, 'Телефон', 30)
    if not re.fullmatch(r'\+?[0-9 ()-]+', value) or not 7 <= len(re.sub(r'\D', '', value)) <= 15:
        raise ValueError('Укажите телефон с 7–15 цифрами, например +79991234567')
    return value
