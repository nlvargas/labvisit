from types import SimpleNamespace

# Words that change with the kind of business. Templates and bot messages read them from lab.vocab.
VOCAB = {
    "lab": dict(
        service="toma de muestras", item="examen", items="exámenes", items_cap="Exámenes",
        document="orden médica", patient="paciente", patient_cap="Paciente",
        name_label="Nombre completo del paciente", rut_label="RUT del paciente",
        search_hint="Ej: glicemia, TSH, orina", typed_example="hemograma, glicemia, TSH",
        done="Muestra tomada.", results="Resultado exámenes", patient_data="Datos del paciente",
    ),
    "vet": dict(
        service="atención veterinaria", item="servicio", items="servicios", items_cap="Servicios",
        document="", patient="mascota", patient_cap="Mascota",
        name_label="Nombre de tu mascota", rut_label="Tu RUT (tutor)",
        search_hint="Ej: consulta, vacuna, desparasitación", typed_example="consulta, vacuna antirrábica",
        done="Atención realizada.", results="Resultados", patient_data="Datos de tu mascota",
    ),
    "physio": dict(
        service="kinesiología", item="servicio", items="servicios", items_cap="Servicios",
        document="orden médica", patient="paciente", patient_cap="Paciente",
        name_label="Nombre completo del paciente", rut_label="RUT del paciente",
        search_hint="Ej: evaluación, sesión, masaje", typed_example="evaluación, sesión de kinesiología",
        done="Atención realizada.", results="Resultados", patient_data="Datos del paciente",
    ),
}


def vocab(business, home_visits):
    words = dict(VOCAB.get(business, VOCAB["lab"]))
    words["home_visits"] = home_visits
    words["visit"] = "visita" if home_visits else "hora"
    words["visit_cap"] = words["visit"].capitalize()
    words["title"] = (f"{words['service'].capitalize()} a domicilio" if home_visits
                      else f"Reserva de {words['service']}" if business == "lab" else "Reserva tu hora")
    return SimpleNamespace(**words)
