from types import SimpleNamespace

# Words that change with the kind of business. Templates and bot messages read them from lab.vocab.
VOCAB = {
    "lab": dict(
        service="toma de muestras", item="examen", items="exámenes", items_cap="Exámenes",
        document="orden médica", patient="paciente", patient_cap="Paciente",
        name_label="Nombre completo del paciente", rut_label="RUT del paciente",
        search_hint="Ej: glicemia, TSH, orina", typed_example="hemograma, glicemia, TSH",
        done="Muestra tomada.", results="Resultado exámenes", patient_data="Datos del paciente",
        address_question="¿Dónde te tomamos la muestra?",
    ),
    "vet": dict(
        service="atención veterinaria", item="servicio", items="servicios", items_cap="Servicios",
        document="", patient="mascota", patient_cap="Mascota",
        name_label="Nombre de tu mascota", rut_label="Tu RUT (tutor)",
        search_hint="Ej: consulta, vacuna, desparasitación", typed_example="consulta, vacuna antirrábica",
        done="Atención realizada.", results="Resultados", patient_data="Datos de tu mascota",
        address_question="¿Dónde atendemos a tu mascota?",
    ),
    "physio": dict(
        service="kinesiología", item="servicio", items="servicios", items_cap="Servicios",
        document="orden médica", patient="paciente", patient_cap="Paciente",
        name_label="Nombre completo del paciente", rut_label="RUT del paciente",
        search_hint="Ej: evaluación, sesión, masaje", typed_example="evaluación, sesión de kinesiología",
        done="Atención realizada.", results="Resultados", patient_data="Datos del paciente",
        address_question="¿Dónde te atendemos?",
    ),
    "nursing": dict(
        service="enfermería", item="servicio", items="servicios", items_cap="Servicios",
        document="", patient="paciente", patient_cap="Paciente",
        name_label="Nombre completo del paciente", rut_label="RUT del paciente",
        search_hint="Ej: curación, inyección, sonda", typed_example="curación de herida, inyección intramuscular",
        done="Atención realizada.", results="Resultados", patient_data="Datos del paciente",
        address_question="¿Dónde atendemos al paciente?",
    ),
    "podiatry": dict(
        service="podología", item="servicio", items="servicios", items_cap="Servicios",
        document="", patient="paciente", patient_cap="Paciente",
        name_label="Nombre completo del paciente", rut_label="RUT del paciente",
        search_hint="Ej: uña encarnada, callos, control", typed_example="uña encarnada, callos",
        done="Atención realizada.", results="Resultados", patient_data="Datos del paciente",
        address_question="¿Dónde atendemos al paciente?",
    ),
    "carwash": dict(
        service="lavado", item="servicio", items="servicios", items_cap="Servicios",
        document="", patient="cliente", patient_cap="Cliente",
        name_label="Tu nombre", rut_label="", ask_rut=False,
        search_hint="Ej: lavado full, pulido, tapiz", typed_example="combo full simple, pulido de focos",
        done="Lavado realizado.", results="", patient_data="Tus datos",
        address_question="¿Dónde está el vehículo?",
        coverage_label="Vehículo", coverage_question="¿De qué tamaño es tu vehículo?",
        coverage_error="Elige el tamaño de tu vehículo.", coverage_missing="el tamaño de tu vehículo",
        coverage_phrase="Vehículo {}.",
    ),
}

# Doctors, nurses and therapists under one roof.
VOCAB["homecare"] = {**VOCAB["nursing"], "service": "salud", "search_hint": "Ej: médico, curación, sonda",
                     "typed_example": "médico general, curación de herida"}

# Defaults for businesses that charge by health coverage.
COMMON = dict(
    ask_rut=True, coverage_label="Previsión", coverage_question="¿Cuál es tu sistema previsional de salud?",
    coverage_error="Elige tu sistema previsional.", coverage_missing="tu sistema previsional", coverage_phrase="Con {}.",
)


def vocab(business, home_visits):
    words = {**COMMON, **VOCAB.get(business, VOCAB["lab"])}
    words["home_visits"] = home_visits
    words["visit"] = "visita" if home_visits else "hora"
    words["visit_cap"] = words["visit"].capitalize()
    words["title"] = (f"{words['service'].capitalize()} a domicilio" if home_visits
                      else f"Reserva de {words['service']}" if business == "lab" else "Reserva tu hora")
    return SimpleNamespace(**words)
