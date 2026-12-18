"""National public holidays in Chile (feriados legales), already moved to the day the law sets. Regional ones
(Arica, Chillán) are left out; a business there adds them as a block."""
from datetime import date

HOLIDAYS = {
    date(2026, 1, 1): "Año Nuevo",
    date(2026, 4, 3): "Viernes Santo",
    date(2026, 4, 4): "Sábado Santo",
    date(2026, 5, 1): "Día del Trabajo",
    date(2026, 5, 21): "Glorias Navales",
    date(2026, 6, 21): "Día de los Pueblos Indígenas",
    date(2026, 6, 29): "San Pedro y San Pablo",
    date(2026, 7, 16): "Virgen del Carmen",
    date(2026, 8, 15): "Asunción de la Virgen",
    date(2026, 9, 18): "Fiestas Patrias",
    date(2026, 9, 19): "Glorias del Ejército",
    date(2026, 10, 12): "Encuentro de Dos Mundos",
    date(2026, 10, 31): "Día de las Iglesias Evangélicas",
    date(2026, 11, 1): "Todos los Santos",
    date(2026, 12, 8): "Inmaculada Concepción",
    date(2026, 12, 25): "Navidad",
    date(2027, 1, 1): "Año Nuevo",
    date(2027, 3, 26): "Viernes Santo",
    date(2027, 3, 27): "Sábado Santo",
    date(2027, 5, 1): "Día del Trabajo",
    date(2027, 5, 21): "Glorias Navales",
    date(2027, 6, 21): "Día de los Pueblos Indígenas",
    date(2027, 6, 28): "San Pedro y San Pablo",
    date(2027, 7, 16): "Virgen del Carmen",
    date(2027, 8, 15): "Asunción de la Virgen",
    date(2027, 9, 18): "Fiestas Patrias",
    date(2027, 9, 19): "Glorias del Ejército",
    date(2027, 10, 11): "Encuentro de Dos Mundos",
    date(2027, 10, 31): "Día de las Iglesias Evangélicas",
    date(2027, 11, 1): "Todos los Santos",
    date(2027, 12, 8): "Inmaculada Concepción",
    date(2027, 12, 25): "Navidad",
}


def holiday_name(day):
    return HOLIDAYS.get(day, "")
