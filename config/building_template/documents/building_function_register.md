---
record_type: building_function
owner: "Building manager"
authority: "{NAME}"
source_system: "Building Function Register"
effective_from: 2026-01-01
version: "1"
tables:
  - name: "Building function register"
    maps_to: building_functions
---

# Building Function Register - {NAME}

## How to fill this in

A quarter of what people ask is what the building can **do**: does it bring in fresh air by
itself, is anybody told of a leak, does it carry on in a power cut. This list holds the functions
people ask about. Fill in the lines you know, in any order, and leave the others as they are: a
line without `in_place` is not read. Add lines of your own with a new code.

| column | what to write |
|---|---|
| `in_place` | `Yes`, `Partly` or `No`. A "No" is worth writing: it is an answer |
| `how_it_works` | one or two plain sentences: what the building does, or what is done instead |
| `acts` | `By itself`, `On a schedule` or `By a person`; may be empty |
| `acts_when` | what sets it off, with its limit, such as "CO2 above 1,000 ppm"; may be empty |
| `controlled_by` | the team that can change it, never a person's name; may be empty |
| `limit` | what it does not do, or where it does not reach; may be empty |
| `owner` | the team that answers for this line |

`python scripts/read_back.py {ID}` says how many lines were read and what is wrong in the others.
Most functions come from the service list of the EU's Smart Readiness Indicator (SRI); the rest
are fire, security, access, water, network and assistance.

## Building function register

| code | function | system | in_place | how_it_works | acts | acts_when | controlled_by | limit | asked_as | reference | owner | note |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| BF-001 | Heating and cooling controlled zone by zone | heating |  |  |  |  |  |  | adjust temperature, thermostat, climate control, set a room warmer or cooler | SRI Heating-1a, Cooling-1a |  |  |
| BF-002 | Occupants change the temperature themselves | heating |  |  |  |  |  |  | personal control, turn the heating up or down, my own temperature, override | SRI Heating-1a |  |  |
| BF-003 | Heating set back at night and at weekends | heating |  |  |  |  |  |  | night setback, heating off when closed, weekend mode, holiday mode, energy saving mode | SRI Heating-1a |  |  |
| BF-004 | Heating started early on cold mornings | heating |  |  |  |  |  |  | pre-heat, preheat, optimum start, warm up before we arrive | SRI Heating-1a |  |  |
| BF-005 | Heating and cooling follow whether people are in the room | heating |  |  |  |  |  |  | occupancy-based heating, heat empty rooms, stop heating unused rooms | SRI Heating-1a, Monitoring-3 |  |  |
| BF-006 | Heating and cooling kept from working against each other | cooling |  |  |  |  |  |  | simultaneous heating and cooling, interlock | SRI Cooling-1f |  |  |
| BF-007 | Heating water temperature follows the weather | heating |  |  |  |  |  |  | weather compensation, react to outside temperature, adapt to weather | SRI Heating-1c |  |  |
| BF-008 | Weather forecast used to plan heating and cooling | heating |  |  |  |  |  |  | predict the weather, prepare for a heatwave, cold snap, storm, extreme weather, proactive | SRI Heating-4 |  |  |
| BF-009 | Two boilers share the heating load | heating |  |  |  |  |  |  | backup boiler, boiler sequence, what if a boiler fails, heating breaks down | SRI Heating-2d |  |  |
| BF-010 | Backup for the cooling plant | cooling |  |  |  |  |  |  | chiller failure, air conditioning breaks, redundancy | SRI Cooling-2b |  |  |
| BF-011 | Hot water kept at a safe temperature | hot water |  |  |  |  |  |  | legionella, scalding, hot tap temperature | SRI DHW-1a |  |  |
| BF-012 | Fresh air follows the CO2 level | ventilation |  |  |  |  |  |  | stuffy, CO2 too high, more ventilation, bring in fresh air, air quality control, demand controlled ventilation | SRI Ventilation-1a |  |  |
| BF-013 | Air flushed out after cleaning, painting or an event | ventilation |  |  |  |  |  |  | purge, flush out VOC, chemical smell, paint fumes, air out | SRI Ventilation-1c |  |  |
| BF-014 | Cooling with outside air when it is cool outside | ventilation |  |  |  |  |  |  | free cooling, night cooling, use outside air | SRI Ventilation-3 |  |  |
| BF-015 | Heat recovered from the air that leaves | ventilation |  |  |  |  |  |  | heat recovery, waste heat, reuse heat | SRI Ventilation-2c |  |  |
| BF-016 | Incoming air filtered | ventilation |  |  |  |  |  |  | air filter, pollution, pollen, dust, allergies, HEPA, virus, smoke from outside | SRI Ventilation-6 |  |  |
| BF-017 | Fresh air reduced when the air outside is polluted | ventilation |  |  |  |  |  |  | pollution outside, smog, wildfire smoke | SRI Ventilation-1c |  |  |
| BF-018 | Humidity controlled | ventilation |  |  |  |  |  |  | dry air, humidifier, dehumidifier, damp, mould prevention |  |  |  |
| BF-019 | Windows opened and closed by the building | envelope |  |  |  |  |  |  | automatic windows, open the windows, close windows when it rains, rain sensor | SRI Envelope-2 |  |  |
| BF-020 | Windows locked from a central point | envelope |  |  |  |  |  |  | lock windows, electronic window lock, emergency window lock |  |  |  |
| BF-021 | Building or heating reacts to an open window | envelope |  |  |  |  |  |  | window left open, open window detection | SRI Envelope-2 |  |  |
| BF-022 | Blinds moved by the building | envelope |  |  |  |  |  |  | automatic blinds, shading, glare, sun, solar gain, curtains, smart glass, tinted windows | SRI Envelope-1 |  |  |
| BF-023 | Lights switched by presence | lighting |  |  |  |  |  |  | motion sensor lights, lights turn off, lights go out on me, automatic lights, empty room lights | SRI Lighting-1a |  |  |
| BF-024 | Lights dimmed by daylight | lighting |  |  |  |  |  |  | daylight harvesting, dimming, adjust brightness, natural light | SRI Lighting-2 |  |  |
| BF-025 | Colour of the light follows the time of day | lighting |  |  |  |  |  |  | circadian lighting, warm light, blue light, tunable white, mood lighting |  |  |  |
| BF-026 | Occupants dim or switch the lights themselves | lighting |  |  |  |  |  |  | light switch, turn the lights off, control lighting, lights too bright | SRI Lighting-1a |  |  |
| BF-027 | Electricity made on site | electricity |  |  |  |  |  |  | solar panels, renewable energy, PV, green energy, wind turbine | SRI Electricity-2 |  |  |
| BF-028 | Electricity stored in a battery | electricity |  |  |  |  |  |  | battery storage, store solar energy, peak shaving, excess energy | SRI Electricity-3 |  |  |
| BF-029 | Use moved to when power is cheap or clean | electricity |  |  |  |  |  |  | demand response, off-peak, smart grid, flexible tariff, sell power to the grid | SRI Electricity-8, Monitoring-25 |  |  |
| BF-030 | Power kept for safety when the mains fail | electricity |  |  |  |  |  |  | power cut, blackout, outage, backup generator, UPS, emergency power |  |  |  |
| BF-031 | Whole building runs without the grid | electricity |  |  |  |  |  |  | off-grid, self-sufficient, independent of the grid, net zero | SRI Electricity-8 |  |  |
| BF-032 | Supply voltage and frequency | electricity |  |  |  |  |  |  | electrical system frequency, voltage, hertz, plug type, sockets |  |  |  |
| BF-033 | Sockets switched off when nobody is there | electricity |  |  |  |  |  |  | standby power, plug loads, computers left on, vampire power |  |  |  |
| BF-034 | Electric cars charged | EV charging |  |  |  |  |  |  | charge my car, EV charger, charging station | SRI EV-15 |  |  |
| BF-035 | Car charging slowed when the building needs the power | EV charging |  |  |  |  |  |  | smart charging, load balancing, vehicle to grid | SRI EV-16 |  |  |
| BF-036 | Faults found from the readings | monitoring |  |  |  |  |  |  | fault detection, detect problems, self-diagnosis, broken sensor, something breaks | SRI Monitoring-4 |  |  |
| BF-037 | Failure foreseen before it happens | monitoring |  |  |  |  |  |  | predictive maintenance, predict failure, warn before it breaks, machine learning maintenance | SRI Monitoring-4 |  |  |
| BF-038 | Staff told when a reading crosses a limit | monitoring |  |  |  |  |  |  | alert, warning, notify, alarm when too hot, exceed limit | SRI Monitoring-13 |  |  |
| BF-039 | Occupants warned of poor air, heat or high use | monitoring |  |  |  |  |  |  | warn occupants, notify people, display, traffic light, suggestions to occupants, nudges | SRI Ventilation-6 |  |  |
| BF-040 | One place to see all systems | monitoring |  |  |  |  |  |  | building management system, BMS, dashboard, integration, single platform | SRI Monitoring-30 |  |  |
| BF-041 | Building learns from how it is used | monitoring |  |  |  |  |  |  | artificial intelligence, machine learning, learn habits, adapt, optimise itself, AI control | SRI Monitoring-3 |  |  |
| BF-042 | Energy use shown for each floor | monitoring |  |  |  |  |  |  | energy monitoring, sub-metering, track energy use, consumption per room | SRI Electricity-12 |  |  |
| BF-043 | People counted | monitoring |  |  |  |  |  |  | occupancy counting, how many people, crowd, head count, presence detection | SRI Monitoring-9 |  |  |
| BF-044 | Entry stopped when the building is full | access |  |  |  |  |  |  | capacity limit, overcrowding, too many people, stop entry |  |  |  |
| BF-045 | Fire found automatically | fire |  |  |  |  |  |  | smoke detector, fire detection, fire alarm, heat detector |  |  |  |
| BF-046 | People told to leave in a fire | fire |  |  |  |  |  |  | evacuation alarm, siren, announcement, public address, tannoy |  |  |  |
| BF-047 | Fire service called by the building | fire |  |  |  |  |  |  | call the fire brigade, call 999 automatically, alert emergency services |  |  |  |
| BF-048 | Doors released in a fire | fire |  |  |  |  |  |  | doors unlock, fail safe, fire doors close, locked in during a fire |  |  |  |
| BF-049 | Lifts sent to the ground floor in a fire | fire |  |  |  |  |  |  | lift in a fire, elevator recall, stuck in the lift |  |  |  |
| BF-050 | Fire put out automatically | fire |  |  |  |  |  |  | sprinklers, fire suppression, extinguish |  |  |  |
| BF-051 | Ventilation stopped in a fire | fire |  |  |  |  |  |  | smoke control, smoke extraction, fire dampers |  |  |  |
| BF-052 | Escape route chosen by where the fire is | fire |  |  |  |  |  |  | dynamic exit signs, safest route, guide evacuation |  |  |  |
| BF-053 | Gas and carbon monoxide leaks found | fire |  |  |  |  |  |  | gas leak, carbon monoxide, CO alarm, gas detector |  |  |  |
| BF-054 | Card needed to enter | access |  |  |  |  |  |  | key card, swipe card, biometric, face recognition, mobile key, fob |  |  |  |
| BF-055 | Doors locked and unlocked by the clock | access |  |  |  |  |  |  | automatic locking, lock the doors at night, door schedule |  |  |  |
| BF-056 | Door sensor paused while a door is held open | access |  |  |  |  |  |  | prop a door open, disable door alarm, moving furniture, delivery |  |  |  |
| BF-057 | Forced or held doors reported | security |  |  |  |  |  |  | door left open, forced entry, break in, tailgating, door alarm |  |  |  |
| BF-058 | Building locked down | security |  |  |  |  |  |  | lockdown, active threat, intruder, lock all doors |  |  |  |
| BF-059 | Cameras watched | security |  |  |  |  |  |  | CCTV, video surveillance, cameras recording |  |  |  |
| BF-060 | Suspicious behaviour, fights or shouting recognised | security |  |  |  |  |  |  | detect violence, gunshot, screaming, listen, microphones, sabotage, theft detection, weapon |  |  |  |
| BF-061 | Way out of a panic or help call | security |  |  |  |  |  |  | panic button, call for help, emergency button, SOS |  |  |  |
| BF-062 | Water leaks found | water |  |  |  |  |  |  | leak detection, burst pipe, flooding, water leak at night |  |  |  |
| BF-063 | Water shut off automatically | water |  |  |  |  |  |  | automatic shut-off, stop the water, isolate water |  |  |  |
| BF-064 | Rainwater reused | water |  |  |  |  |  |  | rainwater harvesting, grey water, greywater recycling, reuse water |  |  |  |
| BF-065 | Taps and toilets save water | water |  |  |  |  |  |  | sensor taps, touchless, low flow, water saving, dual flush |  |  |  |
| BF-066 | Drinking water checked | water |  |  |  |  |  |  | water quality monitoring, is the water tested |  |  |  |
| BF-067 | Green roof watered | water |  |  |  |  |  |  | irrigation, plants, garden, greenery, biodiversity, living wall |  |  |  |
| BF-068 | Full bins reported | waste |  |  |  |  |  |  | smart bins, bin full, waste monitoring |  |  |  |
| BF-069 | Toilets cleaned by use | waste |  |  |  |  |  |  | cleaning on demand, usage-based cleaning, dirty toilet alert |  |  |  |
| BF-070 | Free rooms and desks shown | monitoring |  |  |  |  |  |  | find a free room, desk booking, room display, hot desk, available space | SRI Monitoring-9 |  |  |
| BF-071 | Booked room released when nobody comes | monitoring |  |  |  |  |  |  | no-show, ghost booking, auto release, unused booking |  |  |  |
| BF-072 | Room prepared before a booking | monitoring |  |  |  |  |  |  | pre-condition a room, meeting room ready, warm the room before my meeting | SRI Heating-1a |  |  |
| BF-073 | Noise reduced or masked | assistance |  |  |  |  |  |  | noise masking, white noise, soundproof, acoustic, too loud, noise cancelling |  |  |  |
| BF-074 | Doors that open by themselves for wheelchair users | assistance |  |  |  |  |  |  | automatic doors, power assisted door, wheelchair, disabled access |  |  |  |
| BF-075 | Help for blind and deaf people | assistance |  |  |  |  |  |  | braille, visually impaired, hearing loop, deaf, blind, audio guide |  |  |  |
| BF-076 | Way shown to visitors | assistance |  |  |  |  |  |  | wayfinding, indoor navigation, indoor GPS, blue dot, find my way, augmented reality |  |  |  |
| BF-077 | Voice control | assistance |  |  |  |  |  |  | Alexa, speak to the building, voice assistant, talk to the building |  |  |  |
| BF-078 | Systems operated through this assistant | assistance |  |  |  |  |  |  | can you turn on, control the building, remote control, app control |  |  |  |
| BF-079 | Network protected | network |  |  |  |  |  |  | cyber security, hacking, hacked, firewall, encryption, data breach, secure |  |  |  |
| BF-080 | Plant runs when the network is down | network |  |  |  |  |  |  | internet down, wifi fails, system crash, server failure, offline |  |  |  |
| BF-081 | Data backed up | network |  |  |  |  |  |  | backup, data loss, recover data, disaster recovery |  |  |  |
| BF-082 | Data open to researchers and other systems | network |  |  |  |  |  |  | API, open data, download data, share data, research access |  |  |  |
| BF-083 | People recognised or followed | privacy |  |  |  |  |  |  | tracking people, identify me, face recognition, spying, where is a person, personal data |  |  |  |
| BF-084 | Health of people measured | privacy |  |  |  |  |  |  | body temperature, sick, infection, stress level, mood, health monitoring, covid |  |  |  |
| BF-085 | Comfort asked of the occupants | monitoring |  |  |  |  |  |  | satisfaction, feedback, survey, happy, comfort vote |  |  |  |
| BF-086 | Glass that darkens in strong sun | envelope |  |  |  |  |  |  | tinted glass, smart glass, dimmable windows, electrochromic, darken the windows, transparent |  |  |  |
| BF-087 | Germs killed in the air or on surfaces | ventilation |  |  |  |  |  |  | ultraviolet, UV light, UV-C, disinfect, sterilise, bacteria, viruses, flu, germ killing |  |  |  |
| BF-088 | Mould and damp looked for | monitoring |  |  |  |  |  |  | mould, mold growth, condensation, damp walls, fungus, damp smell |  |  |  |
| BF-089 | Smells noticed | monitoring |  |  |  |  |  |  | odour, bad smell, stink, kitchen smell, drain smell, cooking smell, get rid of a smell |  |  |  |
| BF-090 | Air outlets adjusted by the occupants | ventilation |  |  |  |  |  |  | vent above my desk, draught, close the vent, air blowing on me, airflow at a desk, diffuser, cold air on my head |  |  |  |
| BF-091 | Power used by one device or socket measured | electricity |  |  |  |  |  |  | smart plug, which device uses most power, appliance, printer, kettle, fridge, toaster, computer power use, ghost load, outlets in use, unplug |  |  |  |
| BF-092 | Protection against lightning and voltage surges | electricity |  |  |  |  |  |  | lightning strike, lightning rod, surge protection, surge protector, spike, thunderstorm |  |  |  |
| BF-093 | Movement of the structure watched | monitoring |  |  |  |  |  |  | earthquake, seismic, tremor, cracks in the wall, structural health, is the structure sound, subsidence, swaying |  |  |  |
| BF-094 | Readings shown on screens in the building | assistance |  |  |  |  |  |  | dashboard, display panel, digital signage, screen in the lobby, information screen, live display, see the data |  |  |  |
| BF-095 | Reached from a phone | assistance |  |  |  |  |  |  | mobile app, phone app, use my phone, smartphone, download an app, notification on my phone, text message |  |  |  |
| BF-096 | Waiting time for the lifts shown | assistance |  |  |  |  |  |  | how long is the wait for a lift, elevator wait time, elevator busy, lift queue, when is the lift least busy, stairs or lift |  |  |  |
| BF-097 | Music or sounds played | assistance |  |  |  |  |  |  | background music, play music, soundscape, nature sounds, white noise, change the background sound, loudspeakers |  |  |  |
| BF-098 | Loud people or rooms told to be quieter | monitoring |  |  |  |  |  |  | noisy neighbours, noisy coworker, ask them to be quiet, noise warning, noise alert, too loud next door |  |  |  |
| BF-099 | Sensors checked and repaired | monitoring |  |  |  |  |  |  | sensor calibration, sensor battery, replace sensors, sensor maintenance, broken sensor, how accurate are the sensors, wrong reading |  |  |  |
| BF-100 | Failed lamps found | lighting |  |  |  |  |  |  | bulb burned out, lamp broken, light not working, replace a bulb, flickering light |  |  |  |
| BF-101 | Materials chosen for clean air and little waste | waste |  |  |  |  |  |  | sustainable materials, low VOC paint, harmful materials, off-gassing, eco-friendly products, recycled materials, asbestos, toxic |  |  |  |
| BF-102 | Birds, insects and other animals watched | monitoring |  |  |  |  |  |  | wildlife, birds, bees, mice, rats, rodents, insects, pests, cockroaches |  |  |  |
| BF-103 | Parcels and post received | assistance |  |  |  |  |  |  | parcel, package, delivery, mail, post room, courier, food delivery, Amazon |  |  |  |
| BF-104 | Linked with other buildings | network |  |  |  |  |  |  | talk to other buildings, neighbouring buildings, share data with other buildings, smart city, smart grid, compare with other buildings |  |  |  |
