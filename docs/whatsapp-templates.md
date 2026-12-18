# Plantillas de WhatsApp para Meta

Se crean en WhatsApp Manager > Plantillas de mensajes, en la misma cuenta del número que usa el bot. Idioma:
**Español (es)**, el mismo código que `WHATSAPP_VISIT_REMINDER_LANGUAGE`. Cuando Meta las apruebe, se activan
agregando su nombre en `production.env.json` y haciendo deploy.

Meta exige un ejemplo para cada variable; abajo va uno. El orden de los botones importa: la app manda el dato de
cada botón según su posición.

## 1. Recordatorio con confirmación: `recordatorio_confirmacion`

- **Categoría:** Utilidad
- **Se activa con:** `WHATSAPP_VISIT_CONFIRM_TEMPLATE = "recordatorio_confirmacion"`. Reemplaza al recordatorio
  actual (`recordatorio`), que sigue funcionando si este valor queda vacío.
- **Cuándo sale:** la tarde anterior a la visita (de lunes a viernes, entre 18:00 y 21:00; el viernes cubre hasta el
  lunes).

**Cuerpo:**

```
Hola, te recordamos tu reserva con {{1}}: {{2}}.

{{3}}

Puedes ver o cambiar tu reserva aquí: {{4}}

¿Nos confirmas tu asistencia?
```

| Variable | Qué lleva | Ejemplo |
|---|---|---|
| {{1}} | Nombre del negocio | Laboratorio Biodata |
| {{2}} | Día y hora | mañana, viernes 23 de octubre, entre 09:00 y 10:00 |
| {{3}} | Preparación o indicaciones | Recuerda el ayuno de 8 horas: deja de comer a las 01:00 ese día. |
| {{4}} | Link de la reserva | https://itinera.compile.cl/biodata/order/0b9c.../schedule/ |

**Botones (respuesta rápida), en este orden:**

1. `Confirmo`
2. `Cambiar hora`

## 2. Encuesta después del servicio: `encuesta_servicio`

- **Categoría:** Utilidad. Meta a veces clasifica las encuestas como Marketing; si la reclasifica, funciona igual,
  solo cuesta un poco más por mensaje.
- **Se activa con:** `WHATSAPP_REVIEW_TEMPLATE = "encuesta_servicio"` y, en cada negocio, "Ask for review" marcado
  en el admin (con su link de reseñas de Google en "Google review url").
- **Cuándo sale:** 2 horas después de que la visita se marca como realizada (`WHATSAPP_REVIEW_DELAY_HOURS`), entre
  9:00 y 21:00, solo para visitas de los últimos 2 días.

**Cuerpo:**

```
Hola, gracias por elegir a {{1}}. ¿Cómo te fue con tu {{2}}? Elige una nota del 1 al 5.
```

| Variable | Qué lleva | Ejemplo |
|---|---|---|
| {{1}} | Nombre del negocio | Laboratorio Biodata |
| {{2}} | Servicio, según el rubro | toma de muestras (veterinaria: atención veterinaria; kinesiología: kinesiología; lavado: lavado) |

**Botones (respuesta rápida), en este orden:**

1. `5 · Excelente`
2. `4 · Buena`
3. `3 · Regular`
4. `2 · Mala`
5. `1 · Muy mala`

Con más de tres botones, WhatsApp los muestra como una lista ("Ver todas las opciones").
