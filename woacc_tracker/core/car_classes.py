"""Read explicit vehicle classes without treating driver cup categories as classes."""


def car_class(car, sim):
    fields = ("carGroup", "carClass") if sim == "acc" else (
        "car_class", "car_group", "vehicle_class", "model_class", "car_category",
    )
    for field in fields:
        value = car.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip().upper()
    return ""
