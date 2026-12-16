// The only process given the signing seed. No third-party dependencies.
import { createPrivateKey, createPublicKey, sign, verify } from "node:crypto";
import { readFileSync } from "node:fs";
const {keyId, publicKey} = JSON.parse(readFileSync(new URL("public-key.json",import.meta.url)));
const input = readFileSync(0);
const seed = Buffer.from(process.env.DBX_BASTION_ED25519 || "", "base64");
delete process.env.DBX_BASTION_ED25519;
if (seed.length !== 32) throw new Error("Invalid key length");
const key = createPrivateKey({format: "der", type: "pkcs8",
  key: Buffer.concat([Buffer.from("302e020100300506032b657004220420", "hex"), seed])});
seed.fill(0);
if (createPublicKey(key).export({format:"jwk"}).x !== Buffer.from(publicKey,"base64").toString("base64url"))
  throw new Error("Private key does not match the pinned repository key");
const signature = sign(null, input, key);
if (!verify(null, input, createPublicKey(key), signature)) throw new Error("Signature verification failed");
process.stdout.write(JSON.stringify({algorithm: "ed25519", key_id: keyId, signature: signature.toString("base64")}));
