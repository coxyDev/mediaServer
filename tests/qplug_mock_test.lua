-- Exercise roomcast.qplug runtime logic with mocked Q-SYS APIs (lua5.4 tests/qplug_mock_test.lua)
local plug = arg[1] or "qsys/roomcast.qplug"

-- minimal JSON (enough for the test) -----------------------------------------
local json = { null = setmetatable({}, { __tostring = function() return "null" end }) }
function json.encode(t)
  local parts = {}
  for k, v in pairs(t) do parts[#parts + 1] = string.format('"%s":"%s"', k, tostring(v)) end
  return "{" .. table.concat(parts, ",") .. "}"
end
local decodeMap = {}
function json.decode(s) return decodeMap[s] end
package.preload["rapidjson"] = function() return json end

-- mock controls ----------------------------------------------------------------
local function newCtl(name)
  local c = { Name = name, String = "", Boolean = false, Value = 0, Choices = {}, triggered = 0 }
  function c:Trigger() self.triggered = self.triggered + 1 end
  return c
end

dofile(plug)
Properties = {}
for _, p in ipairs(GetProperties()) do Properties[p.Name] = { Value = p.Value } end
Properties["Room Count"].Value = 3
Properties["Debug"].Value = true

local props = {}
for k, v in pairs(Properties) do props[k] = v end
Controls = {}
for _, def in ipairs(GetControls(props)) do
  if def.Count == 1 then Controls[def.Name] = newCtl(def.Name)
  else
    Controls[def.Name] = {}
    for i = 1, def.Count do Controls[def.Name][i] = newCtl(def.Name .. " " .. i) end
  end
end
local layout = GetControlLayout(props)
assert(layout["Play 2"] and layout["Channel 3"] and layout["ChannelsURL"], "layout keys")

-- mock HttpClient: responses keyed by url -------------------------------------
local responses, calls = {}, {}
HttpClient = {}
local function respond(t)
  calls[#calls + 1] = (t.Method or "GET") .. " " .. t.Url .. " " .. (t.Data or "")
  local r = responses[(t.Method or "GET") .. " " .. t.Url] or { 0, nil }
  t.EventHandler(t, r[1], r[2], r[1] == 0 and "timeout" or nil, {})
end
HttpClient.Download = respond
HttpClient.Upload = respond
local timers = {}
Timer = { New = function() local t = {}; function t:Start(s) self.s = s; timers[#timers + 1] = self end; return t end }

-- fixtures
local CH = "CHANNELS"
decodeMap[CH] = { channels = {
  examclock = { name = "Exam Clock", type = "web", url = "http://x/" },
  hall = { name = "Main Hall", type = "stream", url = "rtsp://m/hall" },
} }
local IDLE = "IDLE"
decodeMap[IDLE] = { state = "idle", channel_name = json.null, retries = 0, output_actual = "off" }
local PLAYRESP = "PLAYRESP"
decodeMap[PLAYRESP] = { ok = true, status = { state = "connecting", channel_name = "Main Hall", retries = 0 } }

responses["GET http://chan/list.json"] = { 200, CH }
responses["GET http://10.0.0.1:8080/status"] = { 200, IDLE }
responses["POST http://10.0.0.1:8080/play"] = { 200, PLAYRESP }
responses["POST http://10.0.0.1:8080/stop"] = { 200, PLAYRESP }

Controls.ChannelsURL.String = "http://chan/list.json"
Controls.Token.String = "secret"
Controls.Host[1].String = "10.0.0.1"
Controls.Host[2].String = "10.0.0.2"   -- offline (no response)
Controls.RoomName[1].String = "B12"

-- run plugin runtime
dofile(plug)

assert(#Controls.Channel[1].Choices == 2 and Controls.Channel[1].Choices[1] == "Exam Clock", "choices")
assert(Controls.Online[1].Boolean == true and Controls.State[1].String == "Idle (output off)", "room1 idle")
assert(Controls.Online[2].Boolean == false and Controls.State[2].String == "Offline", "room2 offline")
assert(Controls.Status.Value == 1, "status compromised with one room offline: " .. Controls.Status.String)

-- play by display name
Controls.Channel[1].String = "Main Hall"
Controls.Play[1].EventHandler(Controls.Play[1])
assert(calls[#calls]:find('POST http://10.0.0.1:8080/play {"channel":"hall"}', 1, true), calls[#calls])
assert(Controls.SelectProjectorInput[1].triggered == 1, "projector input trigger fired")
assert(Controls.State[1].String == "Connecting: Main Hall", Controls.State[1].String)
assert(Controls.Active[1].Boolean == true, "active led")

-- raw id from a touch panel also works
Controls.Channel[1].String = "examclock"
Controls.Play[1].EventHandler(Controls.Play[1])
assert(calls[#calls]:find('"channel":"examclock"', 1, true), calls[#calls])

-- projector power off -> stop
local before = #calls
Controls.ProjectorPower[1].Boolean = false
Controls.ProjectorPower[1].EventHandler(Controls.ProjectorPower[1])
assert(calls[before + 1]:find("POST http://10.0.0.1:8080/stop", 1, true), "stop on projector off")

-- broadcast: only configured rooms; room 3 has no host
before = #calls
Controls.BroadcastChannel.String = "Exam Clock"
Controls.BroadcastAll.EventHandler(Controls.BroadcastAll)
local n = 0
for k = before + 1, #calls do if calls[k]:find("/play", 1, true) then n = n + 1 end end
assert(n == 2, "broadcast to 2 configured rooms, got " .. n)

-- empty channel
Controls.Channel[3].String = ""
Controls.Host[3].String = "10.0.0.3"
Controls.Play[3].EventHandler(Controls.Play[3])
assert(Controls.State[3].String == "Select a channel first")

-- timers created
assert(#timers == 2 and timers[1].s > 0, "timers")
print("qplug mock test: all assertions passed")
