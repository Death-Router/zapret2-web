# --wf-raw-part=<windivert filter>  ->  zapret2 directives
#
# winws2 may refine capture with windivert expressions, e.g.
#   --wf-raw-part=@windivert.filter/windivert_part.stun.txt
# Linux has no windivert, and nfqws2 has no option that expresses "ip and port and
# payload offset", so what can be carried over is the *intent*: which transport and
# which payload type the filter was selecting. The directives below are attached to
# the profiles that actually match that traffic, never to the global block (putting
# --out-range/--payload there would change the default of every profile).
#
# Directive grammar (parts separated by "|"):
#   UDR:<spec>     udp ports the filter matched           -> reported to the user
#   TDR:<spec>     tcp ports the filter matched           -> reported to the user
#   E:<expr>       profile filter the directive belongs to, e.g. "udp" or "tcp"
#   O:<range>      --out-range=<range>
#   I:<range>      --in-range=<range>
#   P:<payload>    --payload=<payload>
#   MSG:<text>     warning for the user
#
# An unrecognised filter returns "", and the converter reports that it was dropped.

function wfraw(val,   body, name) {
	body = ""
	name = ""
	if (substr(val, 1, 1) == "@") {
		name = val
		sub(/^@/, "", name)
		sub(/.*[\/\\]/, "", name)
		sub(/\.txt$/, "", name)
	} else {
		body = val
	}

	# explicit payload sniffing filters (files shipped with winws2_builtin)
	if (name == "windivert_part.discord_media" || index(body, "0x00010046"))
		return "UDR:50000-50099,19294-19344|E:udp|O:-n4|P:discord_ip_discovery"
	# the STUN filter sniffs every UDP port, but the marker is a payload that only STUN
# uses; its well-known ports (RFC 5389 plus the TURN range Discord uses) stand in for it
if (name == "windivert_part.stun" || (index(body, "2112A442") && body !~ /inbound/))
		return "UDR:3478-3481|E:udp|O:-n8|P:stun"
	if (name == "windivert_part.stun_bidirectional")
		return "UDR:3478-3481|E:udp|O:-n8|I:-n8|P:stun"
	if (name == "windivert_part.quic_initial_ietf" || index(body, "PayloadLength>=256"))
		return "E:udp|O:-n8|P:quic_initial"
	if (name == "windivert_part.quic_bidirectional")
		return "UDR:443|E:udp|O:-n8|I:-n8|P:quic_initial"
	if (name == "windivert_part.wireguard" || index(body, "0x01000000"))
		return "E:udp|O:-n8|P:wireguard_initiation,wireguard_cookie,wireguard_response"
	if (name == "windivert_part.discord_bidirectional")
		return "UDR:50000-65535|E:udp|O:-n8|I:-n8"
	if (name == "windivert_part.games_udp_bidirectional")
		return "UDR:20000-65535|E:udp|O:-n8|I:-n8"

	# subnet filters: the address ranges cannot be expressed, the ports can
	if (body ~ /remotePort == 80/ && body ~ /remoteAddr/)
		return "TDR:80,443|E:tcp|MSG:subnet filter: only TCP ports 80,443 carried over, the address ranges cannot be"

	return ""
}

# returns directive #idx of a "|"-separated list ("" when absent)
function dirpart(order, idx,   n, parts) {
	n = split(order, parts, "|")
	if (idx > n) return ""
	return parts[idx]
}
function dirkind(d,   i) {
	i = index(d, ":")
	return (i > 0 ? substr(d, 1, i - 1) : d)
}
function dirval(d,   i) {
	i = index(d, ":")
	return (i > 0 ? substr(d, i + 1) : "")
}