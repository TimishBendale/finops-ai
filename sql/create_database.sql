/* Run in SSMS as a login that may create databases, only when the application
   reports that it is not permitted to create the database itself.
   Safe to run repeatedly: it never drops or overwrites anything. */
USE master;
GO
IF DB_ID(N'FinOpsAI') IS NULL
    CREATE DATABASE FinOpsAI;
GO

/* Optional: give a Windows account access. Replace the placeholder first.

USE FinOpsAI;
GO
CREATE USER [YOUR_DOMAIN\your_user] FOR LOGIN [YOUR_DOMAIN\your_user];
ALTER ROLE db_owner ADD MEMBER [YOUR_DOMAIN\your_user];
GO
*/

/* Next step: run "python run.py". Alembic creates all tables. */
