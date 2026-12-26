# Start GraphHopper on http://localhost:8989 (imports the graph on first run, about 4 minutes).
# Needs router\graphhopper-web-11.1.jar and router\data\maryland-latest.osm.pbf; see README.md.
Set-Location $PSScriptRoot
java -Xmx6g -jar graphhopper-web-11.1.jar server config.yml
