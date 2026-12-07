"""Put the picture files behind Tencent Cloud CDN.

The pictures and the videos of a book are the bulky part of this
platform.  Serving them from the server works, but every picture costs
a worker and eats into the server's bandwidth.  With a CDN in front of
the object storage the browser fetches the files from the edge, and the
server only does the work that really needs a server.

How it works:

    * The bucket stays **private**.  Only the CDN has permission to read
      it (that is the "CDN 服务授权" / 回源鉴权).
    * The CDN checks a **TypeA timestamp signature** in the URL.  A URL
      that is older than a few minutes is refused, so a link that was
      copied out of the page stops working.
    * The server hands out the signed URLs.  It never gives the CDN the
      secret key — that key only ever travels from the server to the
      browser inside the URL.

What this script does:

    1. Checks that the bucket is private and that it exists.
    2. Grants the CDN service permission to read the bucket.
    3. Proves that this account owns the domain (a TXT record).
    4. Adds the CDN domain (the source is the COS bucket).
    5. Turns on the TypeA signature check and the Range 回源 for videos.
    6. Asks for a free certificate and puts it on the domain.
    7. Prints the CNAME that has to be set in DNS.

The DNS record has to be added by hand (or with the DNSPod API) —
the script prints it at the end.

How to run it:

    python3 -m platform.setup_cdn --domain cdn.momoenglish.online
"""

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from platform import config, storage_service


# The service type of the domain: "web" (small files), "download"
# (big files) or "media" (video on demand).  The pictures and the
# videos of a book are big files that are downloaded again and again,
# so "download" fits best.  It also makes the CDN ignore the query
# string when it looks for a cached copy.
SERVICE_TYPE = "download"

# The area: "overseas" does not need an ICP filing, and the bucket is
# in Hong Kong anyway.  "mainland" would need the domain to be filed
# with the Chinese Ministry of Industry and Information Technology.
AREA = "overseas"

# How long a signed URL stays usable, in seconds.  Ten minutes is
# enough for a page to load, and short enough that a copied link stops
# working soon.
EXPIRE_SECONDS = 600

# The files the signature check applies to.  Everything the platform
# stores is a picture or a video.
FILE_EXTENSIONS = ["jpg", "jpeg", "png", "webp", "gif", "bmp",
                   "mp4", "webm", "mov", "pdf"]

# The name of the parameter that carries the signature.
SIGN_PARAM = "sign"


# --------------------------------------------------------------------------
# The little helpers
# --------------------------------------------------------------------------

def _secret_id():
    return (config.ENV.get("COS_SECRET_ID") or "").strip()


def _secret_key():
    return (config.ENV.get("COS_SECRET_KEY") or "").strip()


def _region():
    return (config.ENV.get("COS_REGION") or "ap-hongkong").strip()


def _bucket():
    return (config.ENV.get("COS_BUCKET") or "").strip()


def _cdn_secret():
    """The key the signed URLs are made with.

    It has to be 6 to 32 letters and digits, and it must be the same
    as the one that is configured on the CDN side.
    """
    return (config.ENV.get("CDN_AUTH_KEY") or "").strip()


def _cos_client():
    """The COS client."""
    from qcloud_cos import CosConfig, CosS3Client
    cfg = CosConfig(Region=_region(), SecretId=_secret_id(),
                    SecretKey=_secret_key())
    return CosS3Client(cfg)


def _cdn_client():
    """The CDN client."""
    from tencentcloud.common import credential
    from tencentcloud.cdn.v20180606 import cdn_client
    cred = credential.Credential(_secret_id(), _secret_key())
    # The CDN service itself is not bound to a region.
    return cdn_client.CdnClient(cred, "")


def _dnspod_client():
    """The DNSPod client (the DNS of the domain)."""
    from tencentcloud.common import credential
    from tencentcloud.dnspod.v20210323 import dnspod_client
    cred = credential.Credential(_secret_id(), _secret_key())
    return dnspod_client.DnspodClient(cred, "")


def _root_domain(domain):
    """The domain of the account, without any subdomain.

    "cdn.momoenglish.online" -> "momoenglish.online"
    """
    parts = str(domain or "").split(".")
    if len(parts) <= 2:
        return str(domain or "")
    return ".".join(parts[-2:])


# --------------------------------------------------------------------------
# Step 0: the ownership check
# --------------------------------------------------------------------------

def verify_ownership(domain):
    """Prove that this account owns the domain.

    Tencent Cloud asks for a TXT record before a domain is added for
    the first time.  The record goes under the *root* domain
    ("_cdnauth.momoenglish.online"), also when the domain that is
    added is a subdomain.

    The TXT record is added with the DNSPod API, so it is done
    automatically.  Returns True when the check passed.
    """
    client = _cdn_client()
    root = _root_domain(domain)

    print(f"   生成校验记录…")
    try:
        req = _req("CreateVerifyRecordRequest")
        req.Domain = domain
        resp = client.CreateVerifyRecord(req)
    except Exception as exc:
        print(f"⚠️  生成校验记录失败：{exc}")
        return False

    subdomain = resp.SubDomain or "_cdnauth"
    record = resp.Record or ""
    print(f"   需要一条 TXT 记录：{subdomain}.{root} = {record}")

    # Put the record into the DNS.
    if not _add_txt_record(root, subdomain, record):
        print("⚠️  没能自动添加 TXT 记录。请到 DNSPod 控制台手动加：")
        print(f"       主机记录：{subdomain}")
        print(f"       记录类型：TXT")
        print(f"       记录值：{record}")
        return False
    print(f"   ✅ TXT 记录已添加到 DNS，等它生效…")

    # Wait until the record can be seen from the outside.
    for _ in range(12):
        time.sleep(5)
        try:
            req = _req("VerifyDomainRecordRequest")
            req.Domain = domain
            req.VerifyType = "dns"
            resp = client.VerifyDomainRecord(req)
            if resp.Result:
                print("✅ 域名归属权验证通过")
                return True
            print("   还没生效，再等等…")
        except Exception as exc:
            print(f"   验证出错：{exc}")
    print("⚠️  验证没有通过。TXT 记录可能还没生效，过几分钟重跑这个脚本。")
    return False


def _add_txt_record(root, subdomain, record):
    """Add the TXT record to the DNS."""
    try:
        client = _dnspod_client()
    except Exception as exc:
        print(f"   DNSPod 不可用：{exc}")
        return False
    try:
        from tencentcloud.dnspod.v20210323 import models
        req = models.CreateRecordRequest()
        req.Domain = root
        req.SubDomain = subdomain
        req.RecordType = "TXT"
        req.RecordLine = "默认"
        req.Value = record
        req.TTL = 600
        req.Status = "ENABLE"
        client.CreateRecord(req)
        return True
    except Exception as exc:
        # The record may already be there — that is fine.
        if "RecordExist" in str(exc):
            return True
        print(f"   加 TXT 记录失败：{exc}")
        return False


# --------------------------------------------------------------------------
# Step 4: the certificate
# --------------------------------------------------------------------------

def _ssl_client():
    """The SSL certificate client."""
    from tencentcloud.common import credential
    from tencentcloud.ssl.v20191205 import ssl_client
    cred = credential.Credential(_secret_id(), _secret_key())
    return ssl_client.SslClient(cred, "")


def _ensure_ssl_role():
    """Make sure the SSL service may put certificates on the CDN.

    The SSL service needs a service role to do that.  It is created
    once, and then it is there for good.
    """
    try:
        from tencentcloud.cam.v20190116 import cam_client, models
    except ImportError:
        print("   缺少 tencentcloud-sdk-python-cam，跳过角色检查")
        return True
    try:
        from tencentcloud.common import credential
        client = cam_client.CamClient(
            credential.Credential(_secret_id(), _secret_key()), "")
        req = models.CreateServiceLinkedRoleRequest()
        req.QCSServiceName = ["replaceloadcertificate.ssl.cloud.tencent.com"]
        req.Description = "SSL 证书部署到 CDN 用"
        client.CreateServiceLinkedRole(req)
        print("   ✅ 已创建 SSL 服务角色")
    except Exception as exc:
        if "RoleNameInUse" in str(exc) or "已存在" in str(exc):
            print("   ✅ SSL 服务角色已经有了")
            return True
        print(f"   ⚠️  创建服务角色失败：{exc}")
        return False


def setup_https(domain):
    """Get a free certificate and put it on the CDN domain.

    The free certificate (TrustAsia C1 DV Free) is good for three
    months and covers one domain.  It is applied for with DNS as the
    check — the DNS is in this account, so it happens by itself.
    """
    print("\n   HTTPS 证书")
    client = _ssl_client()

    # A certificate that is already there and still good is used.
    cert_id = _find_certificate(client, domain)
    if not cert_id:
        print("   申请免费证书…")
        cert_id = _apply_certificate(client, domain)
        if not cert_id:
            print("⚠️  证书申请失败。可以到 SSL 证书控制台手动申请，"
                  "再在 CDN 控制台里部署。")
            return ""
        print(f"   ⏳ 等待签发（大概 1-5 分钟）…")
        cert_id = _wait_for_certificate(client, cert_id)
        if not cert_id:
            print("⚠️  证书还没签下来，过几分钟重跑这个脚本。")
            return ""
    print(f"   ✅ 证书就绪：{cert_id}")

    # The SSL service needs a role before it may put the certificate
    # on the CDN.
    _ensure_ssl_role()

    print("   部署到 CDN…")
    try:
        from tencentcloud.ssl.v20191205 import models
        req = models.DeployCertificateInstanceRequest()
        req.CertificateId = cert_id
        # "on" means the HTTPS is turned on with it.
        req.InstanceIdList = [f"{domain}|on"]
        req.ResourceType = "cdn"
        client.DeployCertificateInstance(req)
        print("   ✅ 部署任务已提交（大约 1-2 分钟生效）")
    except Exception as exc:
        if "CertificateDeployInstanceEmpty" in str(exc):
            # The certificate is already on the CDN — the SSL service
            # only knows the domains it has put a certificate on
            # before.
            print("   ℹ️  证书可能已经在这个域名上了。")
            print("      用下面的命令确认一下：")
            print(f"      curl -I https://{domain}")
        else:
            print(f"   ⚠️  部署失败：{exc}")
            print("   可以到 CDN 控制台 → 域名管理 → 证书配置 里手动部署。")
    return cert_id


def _find_certificate(client, domain):
    """A certificate for this domain that is still good."""
    from tencentcloud.ssl.v20191205 import models
    try:
        req = models.DescribeCertificatesRequest()
        req.Offset = 0
        req.Limit = 50
        resp = client.DescribeCertificates(req)
    except Exception:
        return ""
    for cert in (resp.Certificates or []):
        # Status 1 means "issued".
        if getattr(cert, "Domain", "") == domain and \
                getattr(cert, "Status", 0) == 1:
            return cert.CertificateId
    return ""


def _apply_certificate(client, domain):
    """Ask for a free certificate for the domain."""
    from tencentcloud.ssl.v20191205 import models
    try:
        req = models.ApplyCertificateRequest()
        req.DomainName = domain
        # DNS_AUTO: the DNS is in this account, so the check happens
        # by itself.
        req.DvAuthMethod = "DNS_AUTO"
        req.PackageType = "83"        # TrustAsia C1 DV Free
        req.ValidityPeriod = "3"      # months
        req.Alias = domain
        req.ProjectId = 0
        req.CsrEncryptAlgo = "RSA"
        req.CsrKeyParameter = "2048"
        resp = client.ApplyCertificate(req)
        return resp.CertificateId
    except Exception as exc:
        print(f"   申请证书失败：{exc}")
        return ""


def _wait_for_certificate(client, cert_id, timeout=600):
    """Wait until the certificate is signed."""
    from tencentcloud.ssl.v20191205 import models
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            req = models.DescribeCertificateDetailRequest()
            req.CertificateId = cert_id
            resp = client.DescribeCertificateDetail(req)
            if resp.Status == 1:
                return cert_id
            print(f"   状态：{resp.StatusName}")
        except Exception as exc:
            print(f"   查询出错：{exc}")
        time.sleep(15)
    return ""


def _req(name):
    """A request object of the CDN API."""
    from tencentcloud.cdn.v20180606 import models
    return getattr(models, name)()


# --------------------------------------------------------------------------
# Step 1: the bucket
# --------------------------------------------------------------------------

def check_bucket():
    """Make sure the bucket is there and is private."""
    bucket = _bucket()
    if not bucket:
        raise SystemExit("COS_BUCKET 没填。先把 .env 配好。")
    client = _cos_client()
    try:
        acl = client.get_bucket_acl(Bucket=bucket)
    except Exception as exc:
        raise SystemExit(f"读不到桶 {bucket}：{exc}")
    # The permission sits in the access control list, not at the top.
    # The owner always has FULL_CONTROL — that does not mean the bucket
    # is public.  What matters is whether *somebody else* may read it.
    # The canned ACL says it plainly, so it is used when it is there.
    canned = (acl.get("CannedACL") or "").lower()
    if canned:
        public = canned not in ("private", "owner", "authenticated-read")
    else:
        grants = ((acl.get("AccessControlList") or {}).get("Grant") or [])
        owner_id = (acl.get("Owner") or {}).get("ID") or ""
        public = False
        for grant in grants:
            permission = grant.get("Permission")
            who = (grant.get("Grantee") or {}).get("ID") or ""
            if who == owner_id:
                continue
            if permission in ("READ", "READ_ACP", "FULL_CONTROL"):
                public = True
    permission = "PUBLIC_READ" if public else "PRIVATE"
    print(f"✅ 桶 {bucket} 存在，权限：{permission}")
    if permission != "PRIVATE":
        print("⚠️  桶不是私有读。CDN 的回源鉴权需要私有桶，"
              "建议在控制台改成「私有读写」。")
    return bucket


def grant_cdn_access(bucket):
    """Let the CDN service read the bucket.

    The bucket policy gets the CDN service identity, so the edge nodes
    can fetch the objects without a signature.
    """
    client = _cos_client()
    uin = _account_uin()
    appid = _appid()
    if not uin or not appid:
        print("⚠️  读不到账号信息，跳过桶策略。")
        print("   请到 COS 控制台 → 存储桶 → 权限管理 → 存储桶访问策略，"
              "点「添加 CDN 服务授权」。")
        return False

    resource = f"qcs::cos:{_region()}:uid/{appid}:{bucket}/*"
    statement = {
        "Action": ["name/cos:GetObject", "name/cos:HeadObject",
                   "name/cos:OptionsObject"],
        "Effect": "allow",
        "Principal": {"qcs": [f"qcs::cam::uin/{uin}:service/cdn"]},
        "Resource": [resource],
    }

    try:
        old = json.loads(client.get_bucket_policy(Bucket=bucket))
    except Exception:
        old = None

    statements = []
    if old and old.get("statement"):
        statements = list(old["statement"])
    # Do not add the same rule twice.
    for item in statements:
        if item.get("Principal", {}).get("qcs") == [
                f"qcs::cam::uin/{uin}:service/cdn"]:
            print("✅ CDN 服务授权已经有了")
            return True
    statements.append(statement)

    try:
        client.put_bucket_policy(Bucket=bucket,
                                 Policy=json.dumps({"version": "2.0",
                                                    "statement": statements}))
    except Exception as exc:
        print(f"⚠️  写桶策略失败：{exc}")
        print("   可以到 COS 控制台 → 存储桶 → 权限管理 → 存储桶访问策略，"
              "点「添加 CDN 服务授权」。")
        return False
    print("✅ 已把 CDN 服务身份写进桶策略（GET / HEAD / OPTIONS Object）")
    return True


def _account_uin():
    """The uin (the number of the account) of the keys."""
    try:
        client = _cos_client()
        acl = client.get_bucket_acl(Bucket=_bucket())
        owner = acl.get("Owner") or {}
        # The owner looks like this:
        #   {"ID": "qcs::cam::uin/100032743635:uin/100032743635"}
        text = owner.get("ID") or owner.get("DisplayName") or ""
        for part in text.split(":"):
            if part.startswith("uin/"):
                return part.split("/", 1)[1].split(":")[0]
    except Exception:
        pass
    return ""


def _appid():
    """The APPID of the account.

    It is the last part of the bucket name ("huiben-1250000000").
    """
    bucket = _bucket()
    if "-" in bucket:
        return bucket.rsplit("-", 1)[1]
    return ""


# --------------------------------------------------------------------------
# Step 2: the CDN domain
# --------------------------------------------------------------------------

def domain_exists(domain):
    """Is the domain already on the CDN?"""
    client = _cdn_client()
    offset = 0
    while True:
        req = _req("DescribeDomainsConfigRequest")
        req.Offset = offset
        req.Limit = 100
        resp = client.DescribeDomainsConfig(req)
        for item in (resp.Domains or []):
            if item.Domain == domain:
                return item
        total = getattr(resp, "TotalNumber", 0) or 0
        offset += 100
        if offset >= total:
            return None


def add_domain(domain, bucket):
    """Add the CDN domain, with the COS bucket as its source."""
    client = _cdn_client()
    req = _req("AddCdnDomainRequest")
    req.Domain = domain
    req.ServiceType = SERVICE_TYPE
    req.Area = AREA

    origin = _req("Origin")
    origin.Origins = [f"{bucket}.cos.{_region()}.myqcloud.com"]
    origin.OriginType = "cos"
    origin.ServerName = f"{bucket}.cos.{_region()}.myqcloud.com"
    # The bucket is private, so the CDN needs this "on" — and it only
    # works after the CDN service authorization above.
    origin.CosPrivateAccess = "on"
    origin.OriginPullProtocol = "https"
    req.Origin = origin

    # The signature check on the edge (防盗链).
    auth = _req("Authentication")
    auth.Switch = "on"
    auth.AuthAlgorithm = "md5"
    type_a = _req("AuthenticationTypeA")
    type_a.SecretKey = _cdn_secret()
    type_a.SignParam = SIGN_PARAM
    type_a.ExpireTime = EXPIRE_SECONDS
    type_a.FileExtensions = FILE_EXTENSIONS
    # "blacklist": only the files in the list above are checked.
    type_a.FilterType = "blacklist"
    auth.TypeA = type_a
    req.Authentication = auth

    # Range 回源: the video can be dragged to any position.
    range_pull = _req("RangeOriginPull")
    range_pull.Switch = "on"
    req.RangeOriginPull = range_pull

    # The cache key: the signature in the address changes every time, so
    # it must not be part of the key — otherwise every address would
    # be a different file in the cache and nothing would ever be
    # cached.
    #
    # "FullUrlCache=off" means "do not use the whole address as the
    # key", so the parameters (the signature) are ignored.  The
    # "download" service type does this on its own already, so only
    # the switch is set here.
    cache_key = _req("CacheKey")
    cache_key.FullUrlCache = "off"
    cache_key.IgnoreCase = "off"
    req.CacheKey = cache_key

    try:
        resp = client.AddCdnDomain(req)
        print(f"✅ 已添加 CDN 域名 {domain}")
        print(f"   RequestId: {resp.RequestId}")
    except Exception as exc:
        print(f"❌ 添加域名失败：{exc}")
        return False
    return True


def wait_for_deploy(domain, timeout=600):
    """Wait until the domain is online."""
    client = _cdn_client()
    deadline = time.time() + timeout
    print("⏳ 等待部署（大约 5 分钟）…")
    while time.time() < deadline:
        try:
            req = _req("DescribeDomainsConfigRequest")
            req.Offset = 0
            req.Limit = 100
            resp = client.DescribeDomainsConfig(req)
            for item in (resp.Domains or []):
                if item.Domain == domain:
                    status = item.Status
                    if status == "online":
                        print("✅ 域名已上线")
                        return True
                    print(f"   状态：{status}")
        except Exception as exc:
            print(f"   查询出错：{exc}")
        time.sleep(20)
    print("⚠️  等待超时。域名可能还需要一些时间，"
          "过几分钟到 CDN 控制台看看。")
    return False


def get_cname(domain):
    """The CNAME the domain has to point to."""
    client = _cdn_client()
    try:
        req = _req("DescribeDomainsConfigRequest")
        req.Offset = 0
        req.Limit = 100
        resp = client.DescribeDomainsConfig(req)
        for item in (resp.Domains or []):
            if item.Domain == domain:
                cname = item.Cname
                if cname:
                    return cname
                # Older domains do not show the CNAME in the list;
                # then it is asked for directly.
                req2 = _req("DescribeDomainsRequest")
                req2.Domain = domain
                resp2 = client.DescribeDomains(req2)
                for d in (resp2.Domains or []):
                    if getattr(d, "Cname", None):
                        return d.Cname
    except Exception as exc:
        print(f"   取 CNAME 出错：{exc}")
    return ""


# --------------------------------------------------------------------------
# The end
# --------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="把绘本平台的图片视频放到腾讯云 CDN 后面")
    parser.add_argument("--domain", required=True,
                        help="CDN 的域名，例如 cdn.momoenglish.online")
    args = parser.parse_args()

    print("=" * 66)
    print("把绘本的文件放到腾讯云 CDN 后面")
    print("=" * 66)

    if not _cdn_secret():
        raise SystemExit(
            "CDN_AUTH_KEY 没填。\n"
            "它是用来给图片地址签名的密钥（6-32 位字母数字），\n"
            "要和你在 CDN 控制台里配的密钥一模一样。\n"
            "可以在 .env 里加：\n"
            "    CDN_AUTH_KEY=你的密钥\n"
            "（没有这个密钥也可以用控制台加域名，只是脚本没法自动配签名）")

    print("\n[1/5] 检查桶")
    bucket = check_bucket()

    print("\n[2/5] 给 CDN 服务授权（让边缘节点能读私有桶）")
    grant_cdn_access(bucket)

    print("\n[3/5] 添加 CDN 域名")
    existing = domain_exists(args.domain)
    if existing:
        print(f"ℹ️  域名 {args.domain} 已经存在（状态：{existing.Status}）。"
              "跳过添加。")
        print("   如果要改配置，请到 CDN 控制台，或者先删掉再加。")
    else:
        # The first time a domain is added, Tencent Cloud wants to know
        # that this account owns it.
        print("\n   域名归属权验证")
        verify_ownership(args.domain)
        print()
        if not add_domain(args.domain, bucket):
            return 1
        wait_for_deploy(args.domain)

    print("\n[4/5] DNS 解析")
    cname = get_cname(args.domain)
    if cname:
        if _setup_dns(args.domain, cname):
            print(f"   ✅ CNAME 已配好：{args.domain} → {cname}")
        else:
            print(f"   ⚠️  没能自动配 CNAME。请到 DNSPod 控制台手动加：")
            print(f"       主机记录：cdn")
            print(f"       记录类型：CNAME")
            print(f"       记录值：{cname}")
    else:
        print(f"   ⚠️  没有取到 CNAME。到 CDN 控制台 → 域名管理 → {args.domain} "
              "看一下。")

    print("\n[5/5] HTTPS 证书")
    setup_https(args.domain)

    print("\n" + "=" * 66)
    print(f"""
✅ CDN 已经配好：{args.domain}

服务器上的 .env（/etc/huiben/huiben.env）要加上：

    CDN_BASE_URL=https://{args.domain}
    CDN_AUTH_KEY=（和 .env 里的一样）

改完重启服务：

    sudo systemctl restart huiben

然后检查一下：

    curl -I http://127.0.0.1:8000/files/generated/某个图片.png
    # 应该看到 302，跳到 cdn.{args.domain.split('.',1)[1]} 开头
""")
    return 0


def _setup_dns(domain, cname):
    """Point the domain to the CDN with a CNAME record."""
    root = _root_domain(domain)
    sub = domain[:-(len(root) + 1)] if domain.endswith(root) else ""
    try:
        client = _dnspod_client()
        from tencentcloud.dnspod.v20210323 import models
        # Is there already a record for this name?
        req = models.DescribeRecordListRequest()
        req.Domain = root
        req.Limit = 100
        resp = client.DescribeRecordList(req)
        for rec in (resp.RecordList or []):
            if rec.Name == sub and rec.Type == "CNAME":
                if rec.Value == cname:
                    return True
                # The record points somewhere else — it is changed.
                req2 = models.ModifyRecordRequest()
                req2.Domain = root
                req2.RecordId = rec.RecordId
                req2.SubDomain = sub
                req2.RecordType = "CNAME"
                req2.RecordLine = getattr(rec, "Line", "默认") or "默认"
                req2.Value = cname
                req2.TTL = 600
                req2.Status = "ENABLE"
                client.ModifyRecord(req2)
                return True
        # There is no CNAME yet.  An A record for the same name has to
        # go first — a name cannot be both.
        for rec in (resp.RecordList or []):
            if rec.Name == sub and rec.Type in ("A", "AAAA"):
                req3 = models.DeleteRecordRequest()
                req3.Domain = root
                req3.RecordId = rec.RecordId
                client.DeleteRecord(req3)
                print(f"   已删掉同名的 {rec.Type} 记录")
        req4 = models.CreateRecordRequest()
        req4.Domain = root
        req4.SubDomain = sub
        req4.RecordType = "CNAME"
        req4.RecordLine = "默认"
        req4.Value = cname
        req4.TTL = 600
        req4.Status = "ENABLE"
        client.CreateRecord(req4)
        return True
    except Exception as exc:
        print(f"   加 CNAME 失败：{exc}")
        return False


if __name__ == "__main__":
    sys.exit(main())
