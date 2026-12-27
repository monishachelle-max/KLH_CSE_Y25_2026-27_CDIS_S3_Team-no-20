# CloudVault

**Design and Implementation of a Secure and Scalable Cloud-Based File Storage and Backup System Using AWS**

*Store, manage and recover your files in a private, versioned Amazon S3 bucket.*

---

## 2. Team Members

| No. | Name | ID Number |
|---|---|---|
| 1 | Monisha Raghini Chelle | 2520030537 |
| 2 | Naliveni Sai Pranavi | 2520030514 |
| 3 | Gurrapu Nikshitha | 2520030512 |

**Supervisor:** Dr. S. Vinay Kumar
**Course:** Cloud Infrastructure and Services (25CS2206E) – CDIS, Y25, KL University Hyderabad

---

## 3. Abstract

CloudVault is a web-based file storage system built with Python Flask and Amazon Web Services. Users upload files through a browser dashboard, and the Flask backend stores them in a private Amazon S3 bucket using Boto3. The dashboard lists the stored files and lets users download and delete them.

Versioning is enabled on the bucket, so S3 keeps every version of a file. Uploading a file with the same name creates a new version, and deleting a file adds a delete marker instead of erasing the data. CloudVault reads this version history, so users can restore a deleted file or an earlier version from the dashboard. Access to S3 is controlled with a least-privilege IAM policy, and the application is being deployed on an Amazon EC2 instance inside a VPC.

## 4. Problem Statement

Traditional local storage (a single computer, pen drive or external disk) has several limitations:

- **Limited accessibility** – files can only be opened on the device where they are stored.
- **Storage constraints** – capacity is fixed and has to be upgraded manually.
- **Security concerns** – files on personal devices are easy to copy, lose or expose, and access cannot be controlled centrally.
- **Risk of data loss** – a deleted, overwritten or corrupted file, or a failed device, usually means the data is gone, because there is no automatic version history.

## 5. Project Objectives

1. Provide **centralized cloud storage** for files using Amazon S3.
2. Allow **flexible file access** through a browser-based dashboard.
3. Support **backup and recovery** using S3 file versioning.
4. Apply **cloud security** using AWS IAM with least-privilege permissions.
5. Gain **practical experience** with cloud infrastructure: S3, IAM, EC2 and VPC.

## 6. Technologies and AWS Services

| Technology | Role in CloudVault | Status |
|---|---|---|
| HTML, CSS, JavaScript | Frontend dashboard (`index.html`, `style.css`, `script.js`) | Used |
| Python Flask | Backend web application and REST API (`app.py`) | Used |
| Boto3 | AWS SDK for Python; the backend uses it to call S3 | Used |
| Amazon S3 | Stores the files in a private, versioned bucket | Used |
| AWS IAM | Policy `CloudVaultS3Access`, IAM user for local access, IAM role for EC2 | Used |
| Amazon VPC | Default VPC, public subnet, internet gateway and security group for EC2 | Used |
| Amazon EC2 | Hosts the application (Ubuntu server `CloudVault-Server`) | In progress |
| Nginx | Reverse proxy on port 80 in front of Gunicorn | In progress |
| Gunicorn | Production WSGI server for Flask on EC2 | In progress |
| Terraform | Infrastructure as Code | Planned |
| Amazon CloudWatch | Monitoring and alarms | Planned |
| AWS CloudTrail | Logging of AWS API activity | Planned |

## 7. System Architecture

The user works in the browser. The frontend sends requests to the Flask backend, which uses Boto3 to read and write objects in Amazon S3. On EC2, Nginx receives requests on port 80 and forwards them to Gunicorn, which runs the Flask app. AWS IAM controls what the backend is allowed to do in S3.

```mermaid
flowchart LR
    U[User browser] -->|HTTP| N[Nginx :80]
    subgraph EC2["EC2 CloudVault-Server (default VPC, public subnet, CloudVault-SG)"]
        N --> G[Gunicorn :8000]
        G --> F[Flask app.py]
    end
    F -->|Boto3| S3[(Amazon S3<br/>versioned bucket<br/>prefix cloudvault/)]
    IAM[AWS IAM<br/>CloudVaultS3Access] -.permissions.-> F
    L[Local development<br/>Flask 127.0.0.1:5000] -->|Boto3, profile cloudvault| S3
```

## 8. Project Functionalities

| Functionality | Status | Description |
|---|---|---|
| File upload | Implemented | Files chosen in the dashboard are uploaded to S3 under the `cloudvault/` prefix |
| File storage | Implemented | Objects are stored in a private S3 bucket with Block Public Access on and SSE-S3 encryption |
| File listing | Implemented | The dashboard lists current files with name, last-modified time and size |
| File download | Implemented | Files are downloaded through the Flask backend |
| File deletion | Implemented | Delete removes the file from the current list; S3 adds a delete marker |
| File versioning | Implemented | Uploading the same name creates a new S3 version; the version history is shown in the app |
| Backup and recovery | Implemented (version-based) | Deleted files and earlier versions can be restored from the dashboard. Scheduled or cross-Region backups are not implemented |
| Health check | Implemented | `/api/health` reports S3 status and versioning status |
| Cloud hosting | In progress | EC2 instance is running; Gunicorn, Nginx and systemd setup is in progress |
| Access management | Implemented | IAM policy limited to one bucket; IAM user for local use, IAM role for EC2 |
| User authentication | Not implemented | Planned (see Future Enhancements) |

## 9. Project Folder Structure

Files in this repository:

```
.
├── .gitignore
├── README.md
├── test_s3_connection.py        # Checks AWS identity and bucket access with Boto3
└── CloudVault/
    ├── test-upload.txt          # Small sample file for testing uploads
    ├── backend/
    │   ├── app.py               # Flask application and S3 API routes
    │   ├── requirements.txt     # Python dependencies
    │   └── test_app.py          # Unit tests (mocked S3)
    └── frontend/
        ├── index.html
        ├── script.js
        └── style.css
```

`.venv`, AWS credential files, `.pem` keys and CSV key files are excluded by `.gitignore` and are never committed.

## 10. Prerequisites

- Python 3 (tested with Python 3.15 on Windows and Python 3.14 on Ubuntu)
- Visual Studio Code
- An AWS account
- AWS CLI v2
- Python packages from `CloudVault/backend/requirements.txt` (Flask, Boto3)
- Git (Git Bash on Windows)

## 11. Setup and Installation

### 11.1 Get the project

```bash
git clone https://github.com/monishachelle-max/KLH_CSE_Y25_2026-27_CDIS_S3_Team-no-20.git
cd KLH_CSE_Y25_2026-27_CDIS_S3_Team-no-20
```

### 11.2 Create and activate a virtual environment (Windows PowerShell)

```powershell
py -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
.\.venv\Scripts\Activate.ps1
```

### 11.3 Install dependencies

```powershell
python -m pip install -r .\CloudVault\backend\requirements.txt
```

### 11.4 Configure the S3 bucket

1. Open Amazon S3 in Region **Asia Pacific (Sydney) ap-southeast-2** and create a **General purpose** bucket.
2. Keep **Block all public access** on.
3. Set **Bucket Versioning** to **Enable**.

### 11.5 Configure IAM permissions

Create a customer-managed policy named `CloudVaultS3Access` (replace the bucket name with yours):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "CloudVaultBucketAccess",
      "Effect": "Allow",
      "Action": ["s3:ListBucket", "s3:ListBucketVersions", "s3:GetBucketVersioning"],
      "Resource": "arn:aws:s3:::<your-bucket-name>"
    },
    {
      "Sid": "CloudVaultObjectAccess",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:GetObjectVersion"],
      "Resource": "arn:aws:s3:::<your-bucket-name>/*"
    }
  ]
}
```

- **Local development:** create an IAM user, attach the policy and create an access key for the CLI.
- **EC2:** create an IAM role for EC2, attach the same policy and attach the role to the instance.

### 11.6 Configure AWS credentials securely

```powershell
aws configure --profile cloudvault
```

Enter the access key ID and secret access key from the downloaded CSV, region `ap-southeast-2` and output `json`. Then run `cls` before taking any screenshot.

Verify:

```powershell
aws sts get-caller-identity --profile cloudvault
aws s3api get-bucket-versioning --bucket <your-bucket-name> --profile cloudvault --region ap-southeast-2
```

The second command should return `"Status": "Enabled"`.

## 12. Execution Instructions

Run these in the **same** PowerShell window, so the environment variables reach Flask:

```powershell
$env:AWS_PROFILE="cloudvault"
$env:AWS_REGION="ap-southeast-2"
$env:AWS_DEFAULT_REGION="ap-southeast-2"
$env:S3_BUCKET_NAME="<your-bucket-name>"
$env:S3_PREFIX="cloudvault/"

python .\test_s3_connection.py

cd CloudVault
..\.venv\Scripts\python.exe .\backend\app.py
```

`test_s3_connection.py` should print "Bucket access successful!" and "S3 connection test completed."

**Local URL:** http://127.0.0.1:5000. The dashboard should show **S3 connection: Online** and **Bucket versioning: Enabled**.

**Health check:** http://127.0.0.1:5000/api/health returns:

```json
{"status":"ok","storage":"s3","versioning_enabled":true,"versioning_status":"enabled","warning":null}
```

**How to test the features:**

1. **Upload:** click *Choose files* and select a file. The message "1 file uploaded to S3" appears.
2. **List:** the file appears in *My Files*, and in S3 under `cloudvault/`.
3. **Download:** click the download arrow on the file.
4. **Versioning:** upload the same file again. In S3, turn on *Show versions* to see two versions.
5. **Delete:** click the delete (×) button. In S3 with *Show versions* on, a delete marker appears.
6. **Recover:** under *Deleted files available to recover*, click *Restore*. The file returns to *My Files*.

**Unit tests:**

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s .\CloudVault\backend -p test_app.py
```

Expected: `Ran 12 tests ... OK`. The tests use a mocked S3 client and do not touch the real bucket.

## 13. AWS Configuration

| Service | Purpose in CloudVault | Configuration used |
|---|---|---|
| Amazon S3 | File storage, versioning and recovery | General purpose bucket in `ap-southeast-2`; Block all public access On; Versioning Enabled; SSE-S3 encryption; object prefix `cloudvault/` |
| AWS IAM | Controls access to S3 | Customer-managed policy `CloudVaultS3Access` limited to one bucket; CLI profile `cloudvault` for local use; role `CloudVault-EC2-Role` for EC2 |
| Amazon VPC | Network for EC2 | Default VPC `172.31.0.0/16`, public subnet in `ap-southeast-2a`, route `0.0.0.0/0` to the internet gateway |
| Amazon EC2 | Hosts the application | `CloudVault-Server`, Ubuntu Server 26.04 LTS, t3.micro, 8 GiB gp3, public IPv4 auto-assigned |
| Security group | Firewall for EC2 | `CloudVault-SG`: SSH 22 and HTTP 80; port 5000 only from the developer's IP during testing |

> Never commit or share AWS access keys, secret keys, passwords or `.pem` private keys. If a key is exposed, deactivate and delete it in IAM and create a new one.

## 14. Current Project Phase and Status

| Component | Current Status | Description |
|---|---|---|
| Frontend dashboard | Completed | Upload, list, download, delete, version history and restore UI |
| Flask backend | Completed | S3 operations through Boto3 and a health endpoint |
| S3 bucket and versioning | Completed | Private, versioned bucket verified in the console and the CLI |
| IAM policy and CLI profile | Completed | Least-privilege policy; CLI identity and bucket access verified |
| Local testing | Completed | Upload, listing, versioning, delete marker and restore tested locally |
| Unit tests | Completed | 12 tests pass with mocked S3 |
| Code on GitHub | Completed | Application code pushed without credentials |
| VPC and EC2 instance | Completed | Default VPC, public subnet, security group; instance running with 3/3 status checks |
| EC2 deployment (Gunicorn, Nginx, systemd) | In progress | Packages installed; IAM role, Gunicorn, Nginx and systemd service being configured |
| Public access through the EC2 IP | Pending | Depends on the deployment step |
| Terraform | Planned | Not implemented yet |
| CloudWatch monitoring | Planned | Not implemented yet |
| CloudTrail logging | Planned | Not implemented yet |
| User authentication | Planned | Not implemented yet |

## 15. Future Enhancements

- **User authentication** – login so that each user only sees their own files.
- **Improved file sharing** – time-limited S3 pre-signed URLs for sharing files.
- **Automated backup scheduling** – S3 lifecycle rules and scheduled or cross-Region backups.
- **Advanced monitoring** – Amazon CloudWatch metrics and alarms, and AWS CloudTrail logging.
- **Infrastructure automation** – define S3, IAM, VPC and EC2 with Terraform.
- **HTTPS** – a domain name with a TLS certificate on Nginx.

## 16. Conclusion

CloudVault shows how Amazon S3 can replace limited local storage with durable, centrally managed cloud storage. Enabling S3 versioning turned simple storage into a backup and recovery system: overwritten and deleted files can be restored from their earlier versions. Building the project gave practical experience with Flask and Boto3, least-privilege IAM policies, VPC networking and EC2. It also taught the habits of testing the AWS identity and bucket access separately before running the application, and of keeping credentials out of code and screenshots.
