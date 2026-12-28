---
record_type: saving_measure
owner: "Facilities Manager"
authority: "Estates"
source_system: "Energy saving register"
effective_from: 2026-09-01
version: "2026.1"
review_due: 2027-09-01
tables:
  - name: "Saving measures"
    maps_to: measures
---

# Energy and water saving register, BuildSys Building (bldg3)

## How to read it

Each row is one change that was made, is planned or was turned down in order to use less energy
or water. **Expected** is the estimate made beforehand. **Measured** is what a meter showed over a
year, compared as the row says; where it is empty nobody has measured it yet. Electricity, gas and
water are never added together.

The money is the saving at the unit rate of the 2026 tariff (electricity 0.2847 GBP per kWh, gas 0.0691
GBP per kWh, water 1.945 GBP per m3), and the payback time is the cost divided by it.

## Saving measures

| code | measure | system | area | saves | status | done_on | planned_for | unit | expected_saving_per_year | measured_saving_per_year | measured_how | cost | money_saved_per_year | currency | payback_years | owner | note |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| SAV-01 | Blinds that follow the sun | envelope | All sides | Electricity | Done | 2024-06-28 |  | kWh | 19500 | 16900 | the energy meters of the cooling plant, one summer against the one before | 44000 | 4811 | GBP | 9.1 | Facilities Manager | Less cooling is needed; also less glare |
| SAV-02 | Lights by the windows dimmed by daylight | lighting | Perimeter rooms, floors 1 to 4 | Electricity | Done | 2025-01-24 |  | kWh | 23000 | 24100 | the floor electricity meters, the year after against the year before | 21500 | 6861 | GBP | 3.1 | Facilities Manager |  |
| SAV-03 | Two oldest air handling units given new fans | ventilation | Air handling units | Electricity | Done | 2025-07-18 |  | kWh | 37000 | 33600 | the energy meters of the plant, the year after against the year before | 28700 | 9566 | GBP | 3.0 | Maintenance contractor |  |
| SAV-04 | Corridors heated to 17 degC in place of 20 degC | heating | Corridors, all floors | Gas | Done | 2025-11-14 |  | kWh | 28000 |  |  | 0 | 1935 | GBP | 0 | Facilities Manager | Not measured: the gas meter was changed in January 2026 |
| SAV-05 | Fresh air led by CO2 in the remaining units | ventilation | Air handling units without it | Electricity | Approved |  | 2027-05-28 | kWh | 42000 |  |  | 51000 | 11957 | GBP | 4.3 | Maintenance contractor |  |
| SAV-06 | Sockets switched off at night | electricity | Offices | Electricity | Proposed |  |  | kWh | 13500 |  |  | 17200 | 3843 | GBP | 4.5 | Facilities Manager |  |
| SAV-07 | Waterless urinals | water | Toilets | Water | Rejected |  |  | m3 | 260 |  |  | 7400 | 506 | GBP | 14.6 | Facilities Manager | Turned down because of the smell in a trial |
